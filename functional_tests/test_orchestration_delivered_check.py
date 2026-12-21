#!/usr/bin/env python3
# test_orchestration_delivered_check.py
"""
Functional test for the answer check judging what the turn delivers.
Version: 1.0.262
Implemented in: 1.0.147

This test ensures, with the plans, checks and files two turns of test run 21 saved
(fixtures/orchestration_delivered_check_cases.json), that each part of an answer's check is
judged when the step that owns it has run:

- a file a render step of the plan makes after the answer step is one of the outputs the run
  delivers with the answer, typed from the plan. A requested item that such a file provides is
  not asked of the answer step, and is settled against the files the run produced. ARMY-08
  turn 3 asked the answer step for a "DOCX export", spent a correction on it, and told the
  person part of the request may not be covered while the next step made the file;
- the run's record lists the files the turn delivers, and a step that runs after the answer
  step is ``runs_before_delivery``. A statement about the run's own work that rests on such a
  step holds once that step has made its file. FAA-10 turn 2 stated as a difference that the
  record showed ``"state":"not_run_yet"`` for a file the next step made;
- the reply's note is built from the checks as they stand after all steps have run: nothing is
  said to be missing that a later step made, and a file that was not made is still stated, as
  a missing item and as a difference;
- an answer held to gather again keeps its check as it was made.

What waits for which step comes from typed facts: the plan's render steps, the delivered
outputs an item names and the step a verdict names. In the full turns the models are the only
stubs on the request's path; storage is in memory and the network is blocked.
"""

import importlib
import json
import os
import re
import sys
from copy import deepcopy
from pathlib import Path

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401 (fixtures)
from test_support.app_stubs import APP_ROOT  # noqa: E402
from test_support.orchestration_harness_execution import compose_step, input_binding, render_step  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

claims = importlib.import_module("functions_claim_check")
completeness = importlib.import_module("functions_task_completeness")

CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "orchestration_delivered_check_cases.json").read_text(encoding="utf-8"),
)
ARMY, FAA = CASES["army08_t3"], CASES["faa10_t2"]
POLICY = {"enabled": True, "max_corrections": 2, "report_stated_gaps": True, "claim_check": True}

# What the answer step of ARMY-08 turn 3 wrote, in short: the checklist and the timeline.
CHECKLIST = "Task T1 needs two radios, available at 08:00 UTC."
TIMELINE = "Task T1 comes before task T2."
ARMY_ANSWER = f"{CHECKLIST}\n\n{TIMELINE}"
ARMY_FINDINGS = f"Setup sequence. {CHECKLIST} {TIMELINE}"
# What the answer step of FAA-10 turn 2 wrote, in short: a finding, a gap it states and the
# statement about the file, each as the run saved it.
FINDING = "EX-A recorded 12 delayed arrivals."
FAA_GAP = FAA["saved_gap_statement"]
FAA_MADE = FAA["saved_statement"]
FAA_ANSWER = f"{FINDING} {FAA_GAP}\n\n{FAA_MADE}"
FAA_RECORDS = f"Calculated records. {FINDING}"


def _context(case):
    """The run as the answer step of ``case`` saw it: its plan, what had run and the files made."""
    class Context:
        plan_steps = deepcopy(case["plan"]["steps"])
        task_results = {step_id: object() for step_id in case["completed_before_answer"]}
        failures = []
        artifacts = deepcopy(case["files_made_before_answer"])
        user_request = case["request"]
        completeness_final_step = case["answer_step"]

    step = next(entry for entry in Context.plan_steps if entry["step_id"] == case["answer_step"])
    return Context, step


def _units(marked):
    """The text of each part a labels call was given, by its id, as the server numbered them."""
    units, _marked = claims.number_answer(re.sub(r"⟦u\d+⟧", "", marked))
    return {unit["id"]: unit["text"] for unit in units}


class Model:
    """The check's own model, answering each call from the typed facts the call gives it.

    ``items(payload)`` lists the requested items, ``label(text, items)`` gives a part's role and
    the items it provides, and ``verdict(claim, payload)`` a claim's verdict.
    """

    def __init__(self, *, items, label, verdict):
        self.items, self.label, self.verdict = items, label, verdict
        self.calls = []

    def __call__(self, messages, stage, *, response_format=None, **_options):
        payload = json.loads(messages[-1]["content"])
        self.calls.append((stage, payload, response_format, messages[0]["content"]))
        if stage == "completeness_claim_items":
            return json.dumps({"items": self.items(payload)})
        if stage == "completeness_claim_labels":
            texts = _units(payload["answer"])
            labels = {}
            for unit_id in payload["label"]:
                role, provides = self.label(texts[unit_id], payload["items"])
                labels[unit_id] = {"role": role, "addresses": provides, "rests_on": []}
            return json.dumps({"labels": labels, "person_only": []})
        if stage == "completeness_claim_evidence":
            asks_awaits = "awaits" in response_format["json_schema"]["schema"]["$defs"]["verdict"]["properties"]
            verdicts = {}
            for claim in payload["claims"]:
                verdict = dict(self.verdict(claim, payload))
                if not asks_awaits:
                    verdict.pop("awaits", None)
                elif "awaits" not in verdict:
                    verdict["awaits"] = ""
                verdicts[claim["id"]] = verdict
            return json.dumps({"verdicts": verdicts})
        raise AssertionError(f"Unexpected stage {stage}")

    def stage(self, name):
        return [call for call in self.calls if call[0] == name]


def _stated(claim, payload):
    """A claim a piece states word for word is supported by it; any other is silent."""
    for piece, value in payload["evidence"].items():
        if claim["text"] in json.dumps(value, ensure_ascii=False):
            return {"verdict": "supports", "piece": piece, "wording": ""}
    return {"verdict": "silent", "piece": "", "wording": ""}


def _item_id(items, what):
    return next(item["id"] for item in items if item["what"] == what)


def _rows(case, report):
    """The run's step records once its steps have run, with the answer step's report."""
    return [
        {"step_id": step_id, "status": status,
         **({"task_completeness": deepcopy(report)} if step_id == case["answer_step"] else {})}
        for step_id, status in case["saved_step_statuses"].items()
    ]


def _outputs(case, *, without=()):
    """The files the run produced, as its output service lists them, and the committed ids."""
    outputs = [
        {**output, "output_id": f"output-{index}"} for index, output in enumerate(case["saved_outputs"])
        if output["step_id"] not in without
    ]
    return outputs, {output["output_id"] for output in outputs}


# ------------------------------------------------------------------------------------------
# ARMY-08 turn 3: an export the next step makes is not asked of the answer step
# ------------------------------------------------------------------------------------------

def _army_items(payload):
    """The items the run's check listed: the checklist, the timeline and the export itself."""
    parts = re.findall(r"⟦(r\d+)⟧", payload["request"])
    files = [
        entry["id"] for entry in payload.get("delivered") or ()
        if entry["kind"] == "file" and entry["description"].endswith("docx")
    ]
    linked = {"delivered": []} if "delivered" in payload else {}
    return [
        {"what": "Resource checklist", "request_parts": parts, "deliverables": ["answer"], **linked},
        {"what": "Simple timeline", "request_parts": parts, "deliverables": ["setup_timeline"], **linked},
        # The export is what the delivered file is, when the call is given that file.
        {"what": ARMY["saved_item"], "request_parts": parts, "deliverables": ["setup_report"],
         **({"delivered": files} if "delivered" in payload else {})},
    ]


def _army_label(text, items):
    """Each part provides the checklist or the timeline; no part of the text is an export."""
    return "source", [_item_id(items, "Resource checklist" if text == CHECKLIST else "Simple timeline")]


def _army_check(composition, *, planned):
    """The check of ARMY-08 turn 3's answer: with the files the plan's later steps make, or
    without them, as 1.0.139 gave it. Returns ``(state, corrections asked, model)``."""
    context, step = _context(ARMY)
    model = Model(items=_army_items, label=_army_label, verdict=_stated)
    asked = []

    def answer_again(current, findings):
        asked.append(findings)
        return f"{current}\n\nThis report is ready to export."

    delivered = composition._delivered_outputs(context, step=step) if planned else composition._delivered_outputs(context)
    _answer, state = completeness.check_and_correct(
        ARMY_ANSWER, instruction={"instruction": step["arguments"]["instruction"], **composition._claim_scope(step, context)},
        contract={
            "outputs": step["outputs"], "knowledge_basis": "sources",
            "response_policy": "available_information", "delivery_verified_separately": True,
        },
        evidence={"setup_findings": ARMY_FINDINGS, "user_provided_content": ARMY["request"]},
        policy=POLICY, invoke=model, validate=lambda candidate: [], answer_again=answer_again,
        delivered=delivered, run_record=composition._run_record(step, context), results=("setup_findings",),
        owner_step_id=step["step_id"],
    )
    return state, asked, model


def test_army08_before_the_export_was_asked_of_the_answer_step(initialized_application):
    """The run's own check, reproduced from its plan with what 1.0.139 gave the check."""
    print("Testing ARMY-08 turn 3 as the run checked it...")
    composition = importlib.import_module("functions_orchestration_composition")
    state, asked, _model = _army_check(composition, planned=False)
    saved = ARMY["saved_check"]
    report = completeness.public_completeness_report(state)
    # The same outcome the run saved: one correction, the same finding again, the same reason.
    assert (report["status"], report["reason_code"], report["checks"], report["corrections"]) == (
        saved["status"], saved["reason_code"], saved["checks"], saved["corrections"],
    )
    requested = report["requirements"][0]
    saved_requested = saved["requirements"][0]
    assert (requested["id"], requested["status"], requested["met_by"]) == (
        saved_requested["id"], saved_requested["status"], saved_requested["met_by"],
    )
    assert requested["reason"] == saved_requested["reason"]
    # The answer step was asked for a file it cannot make.
    assert [finding["requested_item"] for finding in asked[0]] == [ARMY["saved_item"]]
    report["delivered_with_gaps"] = True
    note = completeness.unmet_requirements_note([report])
    assert note.startswith(completeness.UNMET_NOTE_HEADING) and claims.SHOWN_MISSING in note
    print("Test passed!")


def test_army08_the_export_is_the_render_steps_and_no_gap_is_stated(initialized_application):
    print("Testing ARMY-08 turn 3 with the export judged when its step has run...")
    composition = importlib.import_module("functions_orchestration_composition")
    execution = importlib.import_module("functions_orchestration_execution")
    context, step = _context(ARMY)
    file_name = ARMY["saved_outputs"][0]["file_name"]

    # Typed from the plan: the render step that has not run, its file and its format.
    assert composition._planned_files(step, context) == [
        {"step_id": "render_setup_report", "file_name": file_name, "output_format": "docx"},
    ]
    assert composition._delivered_outputs(context, step=step) == [
        {"kind": "file", "description": f"{file_name} docx", "awaits": "render_setup_report", "file_name": file_name},
    ]

    state, asked, model = _army_check(composition, planned=True)
    # The items call is given the file as a delivered output, and never which step makes it.
    [(_stage, items_payload, _format, _policy)] = model.stage("completeness_claim_items")
    assert items_payload["delivered"] == [{"id": "d1", "kind": "file", "description": f"{file_name} docx"}]
    # The check passes on the first answer: nothing was asked of the answer step.
    assert (state["status"], state["corrections"], state["checks"], asked) == ("complete", 0, 1, [])
    report = completeness.public_completeness_report(state)
    requested = report["requirements"][0]
    assert (requested["id"], requested["status"], requested["met_by"]) == ("requested_content", "satisfied", "answer")
    assert requested["awaits"] == [{
        "kind": "item", "step_id": "render_setup_report", "file_name": file_name,
        "asked": ARMY["request"], "what": ARMY["saved_item"],
    }]
    assert check_measures(state)["awaited_item_count"] == 1

    # The run's steps have run, and its output service holds the file the run saved.
    outputs, committed = _outputs(ARMY)
    steps, reports, counts = execution.settle_answer_checks(_rows(ARMY, report), outputs, committed)
    assert counts == {"made": 1, "not_made": 0}
    settled = steps[1]["task_completeness"]
    assert settled["status"] == "complete" and "delivered_with_gaps" not in settled
    assert settled["requirements"][0]["status"] == "satisfied" and "awaits" not in settled["requirements"][0]
    assert settled["requirements"][0]["settled"] == [
        {"kind": "item", "step_id": "render_setup_report", "outcome": "made"},
    ]
    # Nothing is said after the answer.
    assert completeness.unmet_requirements_note(reports) == ""
    # Settled once: a delivery that is refreshed finds nothing waiting.
    assert execution.settle_answer_checks(steps, outputs, committed)[0] is None
    print("Test passed!")


@pytest.mark.parametrize("failure", ["no_output", "not_completed", "unavailable", "not_committed"])
def test_army08_an_export_its_step_did_not_make_is_still_stated(initialized_application, failure):
    print(f"Testing ARMY-08 turn 3 when the render step does not make the file ({failure})...")
    composition = importlib.import_module("functions_orchestration_composition")
    execution = importlib.import_module("functions_orchestration_execution")
    state, _asked, _model = _army_check(composition, planned=True)
    report = completeness.public_completeness_report(state)
    outputs, committed = _outputs(ARMY)
    if failure == "no_output":
        outputs, committed = [], set()
    elif failure == "not_completed":
        outputs[0]["state"] = "failed"
    elif failure == "unavailable":
        outputs[0]["available"] = False
    else:
        committed = set()
    steps, reports, counts = execution.settle_answer_checks(_rows(ARMY, report), outputs, committed)
    assert counts == {"made": 0, "not_made": 1}
    settled = steps[1]["task_completeness"]
    assert (settled["status"], settled["reason_code"], settled["delivered_with_gaps"]) == (
        "incomplete", completeness.AWAITED_NOT_MADE, True,
    )
    requested = settled["requirements"][0]
    assert (requested["status"], requested["met_by"]) == ("missing", "not_met")
    assert requested["settled"] == [{"kind": "item", "step_id": "render_setup_report", "outcome": "not_made"}]
    # The reply states it in the person's own words, as any missing item is stated.
    line = f'{claims.SHOWN_MISSING}: "{ARMY["request"]}".'
    assert requested["shown"] == line
    assert completeness.unmet_requirements_note(reports) == f"{completeness.UNMET_NOTE_HEADING}\n- {line}"
    print("Test passed!")


def check_measures(state):
    return completeness.check_measures(state)


# ------------------------------------------------------------------------------------------
# FAA-10 turn 2: a statement about a file the next step makes
# ------------------------------------------------------------------------------------------

def _faa_items(payload):
    return [{
        "what": "Brief completion summary and grounded briefing content",
        "request_parts": re.findall(r"⟦(r\d+)⟧", payload["request"]), "deliverables": ["answer"],
        **({"delivered": []} if "delivered" in payload else {}),
    }]


def _faa_label(text, items):
    role = "absence" if text == FAA_GAP else claims.WORK if text == FAA_MADE else "source"
    return role, [] if role == claims.WORK else [items[0]["id"]]


def _faa_verdict(claim, payload):
    """The statement about the file is judged by the run's record: by the file it lists for
    the step that makes it, and against a step the record says has not run."""
    if claim["kind"] != claims.WORK:
        return _stated(claim, payload)
    record = payload["evidence"][claims.RUN_RECORD_PIECE]
    maker = next(
        step for step in record["steps"]
        if step.get("makes_file") and step["makes_file"]["file_name"] in claim["text"]
    )
    if maker["state"] == "not_run_yet":
        # What the run's check answered (1.0.139): the record said the step had not run.
        # The record's step and field the contradiction rests on (from 1.0.262).
        return {
            "verdict": "contradicts", "piece": claims.RUN_RECORD_PIECE, "wording": '"state":"not_run_yet"',
            "record_step": maker["step_id"], "record_field": claims.RECORD_STATE,
        }
    return {
        "verdict": "supports", "piece": claims.RUN_RECORD_PIECE, "wording": "",
        "awaits": maker["step_id"] if maker["state"] == claims.STATE_BEFORE_DELIVERY else "",
    }


def _faa_check(composition, *, record=None):
    context, step = _context(FAA)
    model = Model(items=_faa_items, label=_faa_label, verdict=_faa_verdict)
    record = record or composition._run_record(
        step, context, pieces={("step", "calculate_summary", "records"): "calculated_records"},
    )
    requirements, saved = claims.assess_claims(
        FAA_ANSWER, instruction=composition._claim_scope(step, context),
        contract={"knowledge_basis": "sources"},
        evidence={"calculated_records": FAA_RECORDS, "user_provided_content": FAA["request"]},
        invoke=model, stated_gaps=True, delivered=composition._delivered_outputs(context, step=step),
        run_record=record, results=("calculated_records",),
    )
    return {item["id"]: item for item in requirements}, saved, model, record


def _noted(line):
    """A line as the reply's note writes it: a backtick is written as a quote."""
    return line.replace("`", "'")


def _report(requirements, **fields):
    """A step's public report holding these requirements, as a check that passed leaves it."""
    return {"version": 2, "status": "complete", "reason_code": "", "requirements": list(requirements.values()), **fields}


def test_faa10_before_the_record_said_the_files_step_had_not_run(initialized_application):
    """The run's own difference, reproduced from its plan with the record 1.0.139 gave the check."""
    print("Testing FAA-10 turn 2 as the run checked it...")
    composition = importlib.import_module("functions_orchestration_composition")
    context, step = _context(FAA)
    record = composition._run_record(step, context)
    # The record as 1.0.139 built it: the step after the answer step had not run, and the
    # files were only those already made.
    for entry in record["steps"]:
        if entry["state"] == claims.STATE_BEFORE_DELIVERY:
            entry["state"] = "not_run_yet"
    record["files"] = [entry for entry in record["files"] if "made_by" not in entry]
    requirements, _saved, _model, _record = _faa_check(composition, record=record)
    held = requirements["claims_hold"]
    saved = next(item for item in FAA["saved_check"]["requirements"] if item["id"] == "claims_hold")
    assert held["status"] == saved["status"] == "conflicting"
    # The run quoted the record's own field; from 1.0.262 the server writes what the record shows.
    assert '"state":"not_run_yet"' in saved["differences"][0]
    title = next(entry["title"] for entry in record["steps"] if entry["step_id"] == "render_word_brief")
    difference = f'The answer says "{FAA_MADE}"; this run\'s record shows the step "{title}" did not run.'
    assert held["differences"] == [difference]
    note = completeness.unmet_requirements_note([_report(requirements, delivered_with_gaps=True)])
    # The reply said so to the person, as a difference.
    assert note == f"{completeness.DIFFERENCES_NOTE_HEADING}\n- {_noted(difference)}"
    print("Test passed!")


def test_faa10_the_statement_holds_once_the_step_has_made_the_file(initialized_application):
    print("Testing FAA-10 turn 2 with the statement judged when the file's step has run...")
    composition = importlib.import_module("functions_orchestration_composition")
    execution = importlib.import_module("functions_orchestration_execution")
    requirements, saved, model, record = _faa_check(composition)
    file_name = "daily_exercise_performance_briefing.docx"

    # The record is of what the turn delivers: the steps that ran, this step, the step that
    # runs before delivery with the file it makes, and every file the run delivers.
    assert [(entry["step_id"], entry["state"]) for entry in record["steps"]] == [
        ("prepare_tabular_context", "completed"), ("calculate_summary", "completed"),
        ("analyze_narrative_guidance", "completed"), ("draft_slide_deck", "completed"),
        ("render_summary_csv", "completed"), ("render_slide_deck", "completed"),
        ("draft_word_brief", "this_step"), ("render_word_brief", claims.STATE_BEFORE_DELIVERY),
    ]
    assert record["files"] == [
        {"file_name": "daily_exercise_performance_summary.csv", "output_format": "csv"},
        {"file_name": "daily_exercise_performance_briefing.pptx", "output_format": "pptx"},
        {"file_name": file_name, "output_format": "docx", "made_by": "render_word_brief"},
    ]
    assert "not_run_yet" not in json.dumps(record)

    # Only the call that holds the run's record asks which step a verdict rests on, as a closed
    # choice among the steps that run before delivery.
    asked = model.stage("completeness_claim_evidence")
    work = [call for call in asked if claims.RUN_RECORD_PIECE in call[1]["evidence"]]
    assert [claim["text"] for call in work for claim in call[1]["claims"]] == [FAA_MADE]
    properties = work[0][2]["json_schema"]["schema"]["$defs"]["verdict"]["properties"]
    assert properties["awaits"] == {"type": "string", "enum": ["", "render_word_brief"]}
    assert claims.AWAITS_POLICY in work[0][3]
    for call in asked:
        if call not in work:
            assert "awaits" not in call[2]["json_schema"]["schema"]["$defs"]["verdict"]["properties"]
            assert claims.AWAITS_POLICY not in call[3]

    # No difference: the statement holds, and waits for the step that makes the file.
    held = requirements["claims_hold"]
    assert held["status"] == "satisfied" and "differences" not in held and "shown" not in held
    assert held["awaits"] == [{
        "kind": "claim", "step_id": "render_word_brief", "file_name": file_name, "said": f'"{FAA_MADE}"',
    }]
    assert saved["counts"]["awaited_claim_count"] == 1 and saved["counts"]["contradicted_finding_count"] == 0
    # The gap the answer states is still a stated gap.
    assert requirements["i1"]["met_by"] == "stated_gap"

    outputs, committed = _outputs(FAA)
    report = _report(requirements)
    steps, reports, counts = execution.settle_answer_checks(_rows(FAA, report), outputs, committed)
    assert counts == {"made": 1, "not_made": 0}
    settled = next(row for row in steps if row["step_id"] == "draft_word_brief")["task_completeness"]
    assert settled["status"] == "complete" and "delivered_with_gaps" not in settled
    [claims_hold] = [item for item in settled["requirements"] if item["id"] == "claims_hold"]
    assert claims_hold["status"] == "satisfied" and "differences" not in claims_hold
    assert completeness.unmet_requirements_note(reports) == ""
    print("Test passed!")


def test_faa10_a_file_its_step_did_not_make_is_stated_as_a_difference(initialized_application):
    print("Testing FAA-10 turn 2 when the render step does not make the Word file...")
    composition = importlib.import_module("functions_orchestration_composition")
    execution = importlib.import_module("functions_orchestration_execution")
    requirements, _saved, _model, _record = _faa_check(composition)
    outputs, committed = _outputs(FAA, without=("render_word_brief",))
    steps, reports, counts = execution.settle_answer_checks(_rows(FAA, _report(requirements)), outputs, committed)
    assert counts == {"made": 0, "not_made": 1}
    settled = next(row for row in steps if row["step_id"] == "draft_word_brief")["task_completeness"]
    assert (settled["status"], settled["reason_code"], settled["delivered_with_gaps"]) == (
        "incomplete", completeness.AWAITED_NOT_MADE, True,
    )
    [claims_hold] = [item for item in settled["requirements"] if item["id"] == "claims_hold"]
    difference = (
        f'The answer says "{FAA_MADE}"; this run\'s record shows '
        '"the step that makes daily_exercise_performance_briefing.docx did not complete".'
    )
    assert (claims_hold["status"], claims_hold["met_by"], claims_hold["differences"]) == (
        "conflicting", "not_met", [difference],
    )
    # A difference is information for the person: it is stated, under its own heading.
    assert completeness.unmet_requirements_note(reports) == (
        f"{completeness.DIFFERENCES_NOTE_HEADING}\n- {_noted(difference)}"
    )
    print("Test passed!")


# ------------------------------------------------------------------------------------------
# The typed facts
# ------------------------------------------------------------------------------------------

def test_what_waits_is_typed_and_a_verdict_must_name_a_step_the_record_lists():
    print("Testing the typed fields of what waits for a later step...")
    record = {"steps": [
        {"step_id": "read", "state": "completed"},
        {"step_id": "write", "state": "this_step"},
        {"step_id": "export", "state": claims.STATE_BEFORE_DELIVERY, "makes_file": {"file_name": "a.docx"}},
        {"step_id": "notify", "state": claims.STATE_BEFORE_DELIVERY},
        {"step_id": "old", "state": "disabled", "makes_file": {"file_name": "b.docx"}},
    ]}
    assert claims.awaited_steps(record) == {"export": "a.docx", "notify": ""}
    assert claims.awaited_steps(None) == {} and claims.awaited_steps({"steps": "x"}) == {}

    def reply(**verdict):
        return json.dumps({"verdicts": {"u1": {"verdict": "supports", "piece": "run_record", "wording": "", **verdict}}})

    kept = claims.normalize_verdicts(reply(awaits="export"), ["u1"], ["run_record"], awaited=["export"])
    assert kept["u1"] == {"verdict": "supports", "piece": "run_record", "wording": "", "awaits": "export"}
    # A step the call did not list is not a verdict the format allows: the call is asked again.
    with pytest.raises(claims.ClaimCheckError) as refused:
        claims.normalize_verdicts(reply(awaits="elsewhere"), ["u1"], ["run_record"], awaited=["export"])
    assert refused.value.details == {"reply_rule": "verdict_invalid"}
    # Only a verdict of supports waits: a contradiction is a finding now.
    against = json.dumps({"verdicts": {"u1": {
        "verdict": "contradicts", "piece": "run_record", "wording": "a.pdf", "awaits": "export",
    }}})
    assert "awaits" not in claims.normalize_verdicts(against, ["u1"], ["run_record"], awaited=["export"])["u1"]
    # A call that holds no record asks nothing about steps.
    assert "awaits" not in claims.normalize_verdicts(reply(), ["u1"], ["run_record"])["u1"]

    claim = {"id": "u1", "kind": claims.WORK, "rests_on": []}
    waits = {"verdict": "supports", "piece": "run_record", "wording": "", "awaits": "export"}
    stands = {"verdict": "supports", "piece": "notes", "wording": ""}
    assert claims.decide([claim], [{"u1": waits}], {}, basis="sources")["u1"]["awaits"] == ["export"]
    # A claim a piece supports without waiting holds whatever the later step does.
    assert "awaits" not in claims.decide([claim], [{"u1": waits}, {"u1": stands}], {}, basis="sources")["u1"]

    numbered = claims.delivered_outputs([
        {"kind": "file", "description": "made.csv csv"},
        {"kind": "file", "description": "a.docx docx", "awaits": "export", "file_name": "a.docx"},
    ])
    assert numbered == [
        {"id": "d1", "kind": "file", "description": "made.csv csv"},
        {"id": "d2", "kind": "file", "description": "a.docx docx", "awaits": "export", "file_name": "a.docx"},
    ]
    items, _unreferenced = claims.normalize_items(json.dumps({"items": [
        {"what": "The CSV", "request_parts": ["r1"], "deliverables": [], "delivered": ["d1"]},
        {"what": "The Word file", "request_parts": ["r1"], "deliverables": [], "delivered": ["d1", "d2"]},
    ]}), [{"id": "r1", "text": "Make both files."}], [], numbered)
    assert "awaits" not in items[0] and items[1]["awaits"] == ["export"]
    # 12 from gap round speed: verdicts are kept by the pieces their call held.
    assert claims.CLAIM_CHECK_VERSION == 12
    print("Test passed!")


def test_a_report_with_nothing_awaited_is_left_as_it_is():
    print("Testing reports that wait for nothing...")
    report = {"version": 2, "status": "incomplete", "delivered_with_gaps": True, "requirements": [
        {"id": "requested_content", "status": "missing", "shown": "Part of what you asked for may not be covered."},
    ]}
    assert completeness.settle_awaited(report, {"export"}) == (report, {"made": 0, "not_made": 0})
    assert completeness.settle_awaited(report, {"export"})[0] is report
    assert completeness.settle_awaited(None, ()) == (None, {"made": 0, "not_made": 0})
    # A requirement that was already unmet keeps what it says and adds the file's line.
    waiting = {"version": 2, "status": "incomplete", "delivered_with_gaps": True, "requirements": [{
        "id": "requested_content", "status": "missing", "met_by": "not_met",
        "shown": f'{claims.SHOWN_MISSING}: "the totals".',
        "awaits": [{"kind": "item", "step_id": "export", "file_name": "a.docx", "asked": "Export it."}],
    }]}
    settled, counts = completeness.settle_awaited(waiting, ())
    assert counts == {"made": 0, "not_made": 1}
    assert settled["requirements"][0]["shown"] == (
        f'{claims.SHOWN_MISSING}: "the totals". {claims.SHOWN_MISSING}: "Export it.".'
    )
    assert waiting["requirements"][0]["awaits"], "the report given is not changed"
    print("Test passed!")


def test_a_statement_that_waits_on_a_step_that_makes_no_file_is_settled_by_that_steps_status(initialized_application):
    """A later step need not be a render step: one that makes no file did its work when it completed."""
    print("Testing a statement that rests on a later step that makes no file...")
    said = '"A slide deck was also drafted."'
    report = {"version": 2, "status": "complete", "reason_code": "", "requirements": [{
        "id": "claims_hold", "status": "satisfied", "met_by": "answer",
        "awaits": [{"kind": "claim", "step_id": "draft_deck", "file_name": "", "said": said}],
    }]}
    settled, counts = completeness.settle_awaited(report, (), {"draft_deck"})
    assert counts == {"made": 1, "not_made": 0}
    assert settled["status"] == "complete" and settled["requirements"][0]["status"] == "satisfied"
    # No file is expected of it, so a file is not what settles it.
    settled, counts = completeness.settle_awaited(report, {"draft_deck"}, ())
    assert counts == {"made": 0, "not_made": 1}
    assert settled["requirements"][0]["differences"] == [
        f"The answer says {said}; this run's record shows \"{claims.SHOWN_STEP_NOT_COMPLETED}\".",
    ]
    # The run's records give both: the steps that completed and the files the run produced.
    execution = importlib.import_module("functions_orchestration_execution")
    rows = [
        {"step_id": "write", "status": "completed", "task_completeness": report},
        {"step_id": "draft_deck", "status": "completed"},
    ]
    steps, reports, counts = execution.settle_answer_checks(rows, [], set())
    assert counts == {"made": 1, "not_made": 0} and completeness.unmet_requirements_note(reports) == ""
    rows[1]["status"] = "failed"
    assert execution.settle_answer_checks(rows, [], set())[2] == {"made": 0, "not_made": 1}
    print("Test passed!")


# ------------------------------------------------------------------------------------------
# Full turns: the answer step, then the step that makes the file
# ------------------------------------------------------------------------------------------

READ = "Setup sequence. Task T1 needs two radios. Task T1 comes before task T2."
TURN_ANSWER = "Task T1 needs two radios. Task T1 comes before task T2."
MADE = "The report is saved as export.md."
CHECK_FORMATS = ("requested_items", "answer_part_labels", "claim_verdicts", "claim_conclusions")
EXPORT_ITEM = "An export of the report"


def _format(call):
    response_format = call.get("response_format")
    if not isinstance(response_format, dict):
        return None
    return (response_format.get("json_schema") or {}).get("name")


def _turn_models(harness, answers):
    """The models of one turn, each call answered by the response format it asks for.

    The request asks for a summary and an export. The summary is provided by every part of the
    answer that is not about the run, and the export by the delivered file. A statement about
    the run's work is supported by the run's record and names the step it rests on.
    """
    answers = list(answers)

    def reply():
        call = harness.model_calls[-1]
        name = _format(call)
        if name == "corrected_answer":
            return json.dumps({"candidate": answers.pop(0)})
        if name not in CHECK_FORMATS:
            return answers.pop(0)
        payload = json.loads(call["messages"][-1]["content"])
        if name == "requested_items":
            parts = re.findall(r"⟦(r\d+)⟧", payload.get("request") or "")
            files = [entry["id"] for entry in payload.get("delivered") or () if entry["kind"] == "file"]
            linked = {"delivered": []} if "delivered" in payload else {}
            return json.dumps({"items": [
                {"what": "A summary of the setup", "request_parts": parts[:1], "deliverables": [], **linked},
                {"what": EXPORT_ITEM, "request_parts": parts[-1:], "deliverables": [],
                 **({"delivered": files} if "delivered" in payload else {})},
            ] if parts else []})
        if name == "answer_part_labels":
            texts = _units(payload["answer"])
            summary = [item["id"] for item in payload["items"] if item["what"] != EXPORT_ITEM]
            return json.dumps({"labels": {
                unit_id: {
                    "role": claims.WORK if texts[unit_id] == MADE else "source",
                    "addresses": [] if texts[unit_id] == MADE else summary, "rests_on": [],
                }
                for unit_id in payload["label"]
            }, "person_only": []})
        if name == "claim_verdicts":
            asks_awaits = "awaits" in call["response_format"]["json_schema"]["schema"]["$defs"]["verdict"]["properties"]
            verdicts = {}
            for claim in payload["claims"]:
                if claim["kind"] == claims.WORK:
                    record = payload["evidence"][claims.RUN_RECORD_PIECE]
                    maker = next(step for step in record["steps"] if step.get("makes_file"))
                    verdict = {
                        "verdict": "supports", "piece": claims.RUN_RECORD_PIECE, "wording": "",
                        "awaits": maker["step_id"] if maker["state"] == claims.STATE_BEFORE_DELIVERY else "",
                    }
                else:
                    verdict = _stated(claim, payload)
                    if asks_awaits:
                        verdict["awaits"] = ""
                if not asks_awaits:
                    verdict.pop("awaits", None)
                verdicts[claim["id"]] = verdict
            return json.dumps({"verdicts": verdicts})
        return json.dumps({"conclusions": {
            entry["id"]: {"follows": True, "reason": ""} for entry in payload["conclusions"]
        }})
    return reply


def _turn(harness, answer):
    """A turn of the shape both run 21 turns had: read, write the answer, then render it."""
    from azure.core import MatchConditions

    # The test answers the check's calls itself, by the response format each asks for.
    harness.claim_stand_in = False
    harness.settings.update({
        "enable_chat_orchestration_completeness_check": True,
        "enable_chat_orchestration_reactive_loop": True,
    })
    harness.turn["content"] = "Summarize the setup sequence. Export the report."
    current = harness.messages.read_item(harness.turn["id"], harness.turn["conversation_id"])
    harness.messages.replace_item(
        harness.turn["id"], harness.turn, etag=current["_etag"], match_condition=MatchConditions.IfNotModified,
    )
    steps = [
        compose_step("read"),
        compose_step("write", inputs={"findings": {"binding": input_binding("read"), "allow_partial": False}}),
        render_step("export", "md", source="write"),
    ]
    models = _turn_models(harness, [READ, answer, answer])
    harness.create(steps, replies=[models] * 24, final_response=input_binding("write", "answer"))


def _answer_report(harness):
    """The answer step's check as the run's record keeps it: the turn's ledger and the steps of
    a run that completed are read from there."""
    rows = harness.read()["execution_steps"]
    return next(row for row in rows if row["step_id"] == "write")["task_completeness"]


def test_a_turn_says_nothing_is_missing_when_the_next_step_makes_the_file(harness):
    print("Testing a full turn whose export and statement wait for the render step...")
    _turn(harness, f"{TURN_ANSWER} {MADE}")
    harness.prepare().execute()
    saved = harness.read()
    assert saved["status"] == "completed", saved.get("failure")
    assert saved.get("attempt_index", 1) == 1 and not saved.get("retry_of_run_id")

    # The answer step's check was given the file the render step makes, before that step ran.
    answer_items = [
        json.loads(call["messages"][-1]["content"]) for call in harness.model_calls
        if _format(call) == "requested_items"
    ][-1]
    assert answer_items["delivered"] == [{"id": "d1", "kind": "file", "description": "export.md md"}]
    # Nothing was asked of the answer step: no correction.
    assert "corrected_answer" not in [_format(call) for call in harness.model_calls]

    report = _answer_report(harness)
    assert (report["status"], report["corrections"]) == ("complete", 0) and "delivered_with_gaps" not in report
    by_id = {item["id"]: item for item in report["requirements"]}
    export = next(item for item in report["requirements"] if item.get("requirement") == EXPORT_ITEM)
    # The step's record keeps the check as it stands once the render step has run.
    assert export["status"] == "satisfied" and "awaits" not in export
    assert export["settled"] == [{"kind": "item", "step_id": "export", "outcome": "made"}]
    assert by_id["claims_hold"]["status"] == "satisfied"
    assert by_id["claims_hold"]["settled"] == [{"kind": "claim", "step_id": "export", "outcome": "made"}]

    content = harness.assistant_messages()[-1]["content"]
    assert content.startswith(f"{TURN_ANSWER} {MADE}")
    assert completeness.UNMET_NOTE_HEADING not in content and completeness.DIFFERENCES_NOTE_HEADING not in content
    assert claims.SHOWN_MISSING not in content
    print("Test passed!")


def test_a_turn_whose_render_step_fails_states_the_file_and_the_statement(harness, monkeypatch):
    print("Testing a full turn whose render step fails...")
    executor = importlib.import_module("functions_orchestration_executor")
    rendering = importlib.import_module("functions_orchestration_rendering")

    service = executor._context_rendering_service

    def unavailable_to_the_render_step(*args, **kwargs):
        # The run's own reading of its files, once the steps have run, is served; the render
        # step is refused the output service, so it makes no file.
        if sys._getframe(1).f_code.co_name == "_dependency_file_outcomes":
            return service(*args, **kwargs)
        raise rendering.OutputError("output_binding_invalid")

    monkeypatch.setattr(executor, "_context_rendering_service", unavailable_to_the_render_step)
    _turn(harness, f"{TURN_ANSWER} {MADE}")
    harness.prepare().execute()
    saved = harness.read()
    assert saved["status"] == "failed" and saved["outcome"] == "partial"

    report = _answer_report(harness)
    assert (report["status"], report["reason_code"], report["delivered_with_gaps"]) == (
        "incomplete", completeness.AWAITED_NOT_MADE, True,
    )
    export = next(item for item in report["requirements"] if item.get("requirement") == EXPORT_ITEM)
    assert export["status"] == "missing"
    assert export["settled"] == [{"kind": "item", "step_id": "export", "outcome": "not_made"}]
    difference = f'The answer says "{MADE}"; this run\'s record shows "the step that makes export.md did not complete".'
    held = next(item for item in report["requirements"] if item["id"] == "claims_hold")
    assert (held["status"], held["differences"]) == ("conflicting", [difference])

    # The reply is the answer, then what was not delivered: the difference, and the missing part.
    content = harness.assistant_messages()[-1]["content"]
    assert content.startswith(f"{TURN_ANSWER} {MADE}")
    assert f"{completeness.DIFFERENCES_NOTE_HEADING}\n- {difference}" in content
    assert f'{completeness.UNMET_NOTE_HEADING}\n- {claims.SHOWN_MISSING}: "Export the report."' in content
    print("Test passed!")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
