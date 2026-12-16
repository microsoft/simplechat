#!/usr/bin/env python3
# test_orchestration_contradictions_delivered.py
"""
Functional test for answers delivered with the differences their final check found.
Version: 1.0.262
Implemented in: 1.0.83

This test ensures, with cases built from the answers of test run 18, that:

- a contradiction the final answer check finds is not a failure (decided 2026-12-07). The
  answer step gets its one correction round, and when the difference remains the answer is
  delivered in the same attempt: no step fails and no further attempt starts. The reply's note
  says what the answer says and what the source says, under a heading of its own, apart from
  what the check could not confirm (USFS-03 turn 1 lost its whole answer over one difference);
- a caveat names a record by its id and a column by its header, never by a field path or a bare
  value (FDA-10 turn 3 listed "prior-reviewer-request-signed-closure" with nothing to say what
  it was);
- the answer's own content is not checked as a claim about the sources. A proposal, such as the
  new accountable role an answer gives each item (ARMY-10 turn 3) or the records it lists to
  request (FDA-10 turn 3), is not asked of the evidence. A statement about the run's own work,
  such as the description of the CSV a later step exports (TRE-10 turn 4), is asked with the
  run's record, which names what each step reads and the file it makes, and with the results the
  answer step reads.

What a part of the answer is, and where it lies, comes from typed structure the run already
has: the roles the labels call assigns, a records output's declared columns, a table's header
and the plan's bindings, never from what the words say. In the full turns the models are the
only stubs on the request's path; storage is in memory and the network is blocked.
"""

import importlib
import json
import os
import re
import sys

import pytest
from azure.core import MatchConditions

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401 (fixtures)
from test_support.app_stubs import APP_ROOT  # noqa: E402
from test_support.orchestration_harness_execution import compose_step, input_binding, render_step  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

claims = importlib.import_module("functions_claim_check")
completeness = importlib.import_module("functions_task_completeness")

SOURCES = {"knowledge_basis": "sources"}
REQUEST = "Check the answer against what it was written from."


def _asks_awaits(response_format):
    """Whether an evidence call asks which later step a verdict rests on (from 1.0.147): one
    that holds the run's record while a step of it runs after the answer step."""
    schema = ((response_format or {}).get("json_schema") or {}).get("schema") or {}
    return "awaits" in ((schema.get("$defs") or {}).get("verdict") or {}).get("properties", {})


class Checker:
    """The claim check's own model, answering each call from what a test gives it.

    ``roles`` maps a part's id to ``(role, ids it rests on)``; any other part is a source claim.
    ``says`` maps a claim's id to ``{piece: (verdict, wording)}``: the first piece of a call it
    names gives the verdict, and a claim it does not name is silent in every piece.
    """

    def __init__(self, roles=None, says=None):
        self.roles = dict(roles or {})
        self.says = dict(says or {})
        self.calls = []

    def __call__(self, messages, stage, *, response_format=None):
        payload = json.loads(messages[-1]["content"])
        self.calls.append((stage, payload))
        if stage == "completeness_claim_items":
            return json.dumps({"items": []})
        if stage == "completeness_claim_labels":
            return json.dumps({"labels": {
                unit_id: {
                    "role": self.roles.get(unit_id, ("source", ()))[0], "addresses": [],
                    "rests_on": list(self.roles.get(unit_id, ("source", ()))[1]),
                }
                for unit_id in payload["label"]
            }, "person_only": []})
        if stage == "completeness_claim_evidence":
            verdicts = {}
            for claim in payload["claims"]:
                said = self.says.get(claim["id"], {})
                piece = next((name for name in payload["evidence"] if name in said), "")
                verdict, wording = said[piece] if piece else ("silent", "")
                verdicts[claim["id"]] = {
                    "verdict": verdict, "piece": piece, "wording": wording,
                    # None of these verdicts rests on a step that runs after the answer step.
                    **({"awaits": ""} if _asks_awaits(response_format) else {}),
                }
            return json.dumps({"verdicts": verdicts})
        if stage == "completeness_claim_conclusions":
            return json.dumps({"conclusions": {
                entry["id"]: {"follows": True, "reason": ""} for entry in payload["conclusions"]
            }})
        raise AssertionError(f"Unexpected stage {stage}")

    def stage(self, name):
        return [payload for stage, payload in self.calls if stage == name]

    def asked(self):
        """The ids of the claims the evidence calls were asked about, in order."""
        return [claim["id"] for payload in self.stage("completeness_claim_evidence") for claim in payload["claims"]]


def _assess(checker, answer, *, contract=SOURCES, evidence, **options):
    requirements, record = claims.assess_claims(
        answer, instruction={"approved_request": REQUEST}, contract=contract, evidence=evidence,
        invoke=checker, **options,
    )
    return {item["id"]: item for item in requirements}, record


def _parts(answer, contract=SOURCES):
    """The parts of an answer as the check numbers them for ``contract``."""
    json_text = claims.json_candidate(contract)
    units, _marked = claims.number_answer(
        answer, json_text=json_text, content=claims.answer_content(contract) if json_text else None,
        records=claims.answer_records(contract) if json_text else None,
    )
    return units


# ------------------------------------------------------------------------------------------
# A contradiction is delivered, with the difference stated (USFS-03 turn 1)
# ------------------------------------------------------------------------------------------

NOTES = "Track T1 runs 12 km north-east from the staging area."
TURN_REQUEST = f"Here are my field notes. {NOTES} Summarize the route for the briefing."
NO_GEOMETRY = "The notes do not contain route geometry."
SAVED_AS = "The summary is also saved as export.md."
# A claim and the fact a piece states that says otherwise, where a piece states it.
STATED_OTHERWISE = {NO_GEOMETRY: NOTES}
CHECK_FORMATS = ("requested_items", "answer_part_labels", "claim_verdicts", "claim_conclusions")


def _format(call):
    """The name of the response format a model call asked for, which says what the call is."""
    response_format = call.get("response_format")
    if not isinstance(response_format, dict):
        return None
    return (response_format.get("json_schema") or {}).get("name")


def _payloads(harness, name):
    return [
        json.loads(call["messages"][-1]["content"]) for call in harness.model_calls if _format(call) == name
    ]


def _units(marked):
    """The text of each part a labels call was given, by its id, as the server numbered them."""
    units, _marked = claims.number_answer(re.sub(r"⟦u\d+⟧", "", marked))
    return {unit["id"]: unit["text"] for unit in units}


def _turn_models(harness, answers, roles=None, gaps=()):
    """The models of one turn, each call answered by the response format it asks for.

    ``answers`` are what the answer steps write, in order; a correction replies with the object it
    is asked for. ``roles`` gives a part's role by its text; any other part is a source claim that
    addresses every requested item. ``gaps`` are parts that say what was gathered does not hold
    something: each is an absence claim that addresses every requested item. A claim a piece
    states word for word is supported by it, and one that says otherwise than a fact a piece
    states is contradicted, with that fact's words. A statement about the run's own work is
    supported by the run's record.
    """
    answers, roles, gaps = list(answers), dict(roles or {}), set(gaps)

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
            return json.dumps({"items": [
                {"what": "A summary of the route", "request_parts": parts[-1:], "deliverables": []},
            ] if parts else []})
        if name == "answer_part_labels":
            texts = _units(payload["answer"])
            return json.dumps({"labels": {
                unit_id: {
                    "role": "absence" if texts[unit_id] in gaps else roles.get(texts[unit_id], "source"),
                    "addresses": [] if texts[unit_id] in roles else [item["id"] for item in payload["items"]],
                    "rests_on": [],
                }
                for unit_id in payload["label"]
            }, "person_only": []})
        if name == "claim_verdicts":
            pieces = {piece: json.dumps(value, ensure_ascii=False) for piece, value in payload["evidence"].items()}
            verdicts = {}
            for claim in payload["claims"]:
                stated = STATED_OTHERWISE.get(claim["text"], "")
                against = next((piece for piece, text in pieces.items() if stated and stated in text), "")
                holds = (
                    claims.RUN_RECORD_PIECE if claims.RUN_RECORD_PIECE in pieces else ""
                ) if claim["kind"] == claims.WORK else next(
                    (piece for piece, text in pieces.items() if claim["text"] in text), "",
                )
                verdicts[claim["id"]] = {
                    "verdict": "contradicts" if against else "supports" if holds else "silent",
                    "piece": against or holds, "wording": stated if against else "",
                }
                if _asks_awaits(call.get("response_format")):
                    # A statement about the run's work rests on the step that makes the file,
                    # which runs after the answer step (from 1.0.147).
                    later = [
                        step["step_id"] for step in payload["evidence"][claims.RUN_RECORD_PIECE]["steps"]
                        if step["state"] == claims.STATE_BEFORE_DELIVERY and step.get("makes_file")
                    ]
                    verdicts[claim["id"]]["awaits"] = (
                        later[0] if later and claim["kind"] == claims.WORK and holds and not against else ""
                    )
            return json.dumps({"verdicts": verdicts})
        return json.dumps({"conclusions": {
            entry["id"]: {"follows": True, "reason": ""} for entry in payload["conclusions"]
        }})
    return reply


def _ask(harness, text):
    """The person's message of the turn."""
    harness.turn["content"] = text
    current = harness.messages.read_item(harness.turn["id"], harness.turn["conversation_id"])
    harness.messages.replace_item(
        harness.turn["id"], harness.turn, etag=current["_etag"], match_condition=MatchConditions.IfNotModified,
    )


def _stored_steps(harness):
    return harness.run_store.list_run_steps(harness.run_id, "owner", "conversation-1")


def _check_on(harness):
    # The test answers the check's calls itself, by the response format each asks for.
    harness.claim_stand_in = False
    harness.settings.update({
        "enable_chat_orchestration_completeness_check": True,
        # A step that fails its check is run again inside the run: nothing here may start that.
        "enable_chat_orchestration_reactive_loop": True,
    })


def test_a_contradiction_is_delivered_in_the_same_attempt_with_the_difference_stated(harness):
    """USFS-03 turn 1: one real difference ended the turn as failed, and its answer was lost."""
    print("Testing that an answer a source contradicts is delivered with the difference...")
    _check_on(harness)
    _ask(harness, TURN_REQUEST)
    models = _turn_models(harness, [NO_GEOMETRY, NO_GEOMETRY])
    harness.create([compose_step()], replies=[models] * 12, final_response=input_binding("prepare", "answer"))
    harness.prepare().execute()

    saved = harness.read()
    assert saved["status"] == "completed", saved.get("failure")
    assert saved.get("attempt_index", 1) == 1 and not saved.get("retry_of_run_id")
    [row] = _stored_steps(harness)
    assert row["status"] == "completed" and not row.get("failure"), row
    report = row["task_completeness"]
    assert (report["status"], report["reason_code"], report["corrections"]) == (
        "incomplete", "completeness_no_progress", 1,
    )
    assert report["delivered_with_gaps"] is True
    difference = f'The answer says "{NO_GEOMETRY}"; a source says "{NOTES}".'
    [held] = [item for item in report["requirements"] if item["id"] == "claims_hold"]
    assert held["status"] == "conflicting" and held["differences"] == [difference]
    # Nothing else in it is unconfirmed, so it adds no line to the other part of the note.
    assert "shown" not in held
    # The answer step was told the source's words and wrote its answer again, once. It wrote the
    # same answer, so the corrections ended there and the answer was delivered: no further check
    # and no further attempt.
    assert [_format(call) for call in harness.model_calls] == [
        None, "requested_items", "answer_part_labels", "claim_verdicts", "corrected_answer",
    ]
    assert report["checks"] == 1
    [correction] = _payloads(harness, "corrected_answer")
    assert {
        "kind": "contradicted", "sentence": NO_GEOMETRY, "source_wording": NOTES, "pieces": ["user_provided_content"],
    } in correction["findings"]

    # The reply is the answer, then the difference, presented as what the check found.
    content = harness.assistant_messages()[-1]["content"]
    assert content.startswith(NO_GEOMETRY)
    assert f"{completeness.DIFFERENCES_NOTE_HEADING}\n- {difference}" in content
    assert completeness.UNMET_NOTE_HEADING not in content
    print("Test passed!")


def test_a_statement_about_the_file_the_run_makes_is_checked_against_the_step_that_makes_it(harness):
    """TRE-10 turn 4: the CSV the run exports was checked against an empty list of files."""
    print("Testing that a work statement is asked with the run's record and the results the step reads...")
    _check_on(harness)
    _ask(harness, TURN_REQUEST)
    steps = [
        compose_step("notes"),
        compose_step("summary", inputs={"notes": {"binding": input_binding("notes"), "allow_partial": False}}),
        render_step("export", "md", source="summary"),
    ]
    models = _turn_models(harness, [NOTES, f"{NOTES} {SAVED_AS}"], roles={SAVED_AS: claims.WORK})
    harness.create(steps, replies=[models] * 20, final_response=input_binding("summary", "answer"))
    harness.prepare().execute()
    assert harness.read()["status"] == "completed", harness.read().get("failure")

    asked = _payloads(harness, "claim_verdicts")
    [work] = [payload for payload in asked if any(claim["kind"] == claims.WORK for claim in payload["claims"])]
    # The statement about the run's work is asked with the run's record and the result the answer
    # step reads, by the name of its input, and the turn's own context (from 1.0.132).
    assert sorted(work["evidence"]) == sorted(["notes", claims.RUN_RECORD_PIECE, claims.TURN_PIECE])
    assert [claim["text"] for claim in work["claims"]] == [SAVED_AS]
    record = work["evidence"][claims.RUN_RECORD_PIECE]
    # Each step says what it reads, and the render step names the file it makes before it runs.
    assert [
        (entry["step_id"], entry["state"], entry.get("reads"), entry.get("makes_file")) for entry in record["steps"]
    ] == [
        ("notes", "completed", None, None),
        ("summary", "this_step", [{"piece": "notes"}], None),
        ("export", claims.STATE_BEFORE_DELIVERY, [{"step_id": "summary", "output_name": "answer"}],
         {"file_name": "export.md", "output_format": "md"}),
    ]
    # The record lists the files the turn delivers: the one the next step makes, with that step.
    assert record["files"] == [{"file_name": "export.md", "output_format": "md", "made_by": "export"}]
    # Every other claim is asked with the evidence, which never holds the run's record.
    for payload in asked:
        if payload is not work:
            assert claims.RUN_RECORD_PIECE not in payload["evidence"]
            assert all(claim["kind"] != claims.WORK for claim in payload["claims"])
    content = harness.assistant_messages()[-1]["content"]
    assert content.startswith(f"{NOTES} {SAVED_AS}")
    assert completeness.DIFFERENCES_NOTE_HEADING not in content and completeness.UNMET_NOTE_HEADING not in content
    print("Test passed!")


# ------------------------------------------------------------------------------------------
# The note
# ------------------------------------------------------------------------------------------

def test_the_note_states_the_differences_first_and_apart_from_what_could_not_be_confirmed():
    print("Testing the two parts of the note...")
    differences = [
        claims.difference_line({"sentence": f"Item {number} is open.", "source_wording": f"Item {number} is closed."})
        for number in range(1, 11)
    ]
    assert differences[0] == 'The answer says "Item 1 is open."; a source says "Item 1 is closed.".'
    unconfirmed = f'{claims.SHOWN_UNSUPPORTED}: "The office opens at 9."'
    requirement = {
        "id": "claims_hold", "requirement": "Every claim of the answer holds against what it was written from.",
        "status": "conflicting", "aspect": "content", "differences": differences, "shown": unconfirmed,
    }
    note = completeness.unmet_requirements_note([{"delivered_with_gaps": True, "requirements": [requirement]}])
    first, second = note.split("\n\n")
    # At most 8 lines a part: past that, the last line of the differences counts the rest.
    assert first.splitlines() == [
        completeness.DIFFERENCES_NOTE_HEADING, *(f"- {line}" for line in differences[:7]), "- And 3 more differences.",
    ]
    assert second.splitlines() == [completeness.UNMET_NOTE_HEADING, f"- {unconfirmed}"]
    # A requirement whose only findings are differences adds nothing to the other part.
    only = {key: value for key, value in requirement.items() if key != "shown"}
    only["differences"] = differences[:1]
    assert completeness.unmet_requirements_note([{"delivered_with_gaps": True, "requirements": [only]}]) == (
        f"{completeness.DIFFERENCES_NOTE_HEADING}\n- {differences[0]}"
    )

    # A cell is named by its column and row, never its path; a statement about the run's work names
    # the run's record; a piece that gave no words says otherwise; a long quote fits the line.
    cell = {"sentence": "Open", "where": {"path": "register[1].status", "column": "status", "row": "FE-S2"},
            "source_wording": "FE-S2 closed on 3 March."}
    assert claims.difference_line(cell) == (
        'The answer says "Open" (status, FE-S2); a source says "FE-S2 closed on 3 March.".'
    )
    work = {"sentence": "The register was exported as a CSV.", "pieces": [claims.RUN_RECORD_PIECE]}
    assert claims.difference_line(work) == (
        'The answer says "The register was exported as a CSV."; this run\'s record shows otherwise.'
    )
    long = claims.difference_line({"sentence": "Item 1 is open.", "source_wording": "Item 1 was closed. " * 60})
    assert len(long) <= claims.SHOWN_CHARS
    assert long.startswith('The answer says "Item 1 is open."; a source says "Item 1')
    print("Test passed!")


# ------------------------------------------------------------------------------------------
# A records cell named by its column and record (FDA-10 turn 3)
# ------------------------------------------------------------------------------------------

FDA_CONTRACT = {
    "knowledge_basis": "sources",
    "outputs": [
        {"name": "records_to_request", "kind": "records-v1", "columns": [
            {"name": "record_id"}, {"name": "supporting_record"}, {"name": "status"},
        ]},
        {"name": "answer", "kind": "markdown-v1"},
    ],
}
FDA_ROWS = [
    {"record_id": "intake-acknowledgement", "supporting_record": "Intake acknowledgement letter", "status": "Open"},
    {"record_id": "prior-inspection-follow-up", "supporting_record": "Follow-up memo for the prior inspection",
     "status": "Open"},
    {"record_id": "corrective-action-plan", "supporting_record": "Signed corrective action plan", "status": "Open"},
    {"record_id": "prior-reviewer-request-signed-closure",
     "supporting_record": "Signed closure record for the exercise reviewer request", "status": "Open"},
]
FDA_ANSWER = json.dumps({
    "records_to_request": FDA_ROWS, "answer": "Request these four records before the review closes.",
})


def test_a_records_cell_is_named_by_its_column_and_its_record():
    """FDA-10 turn 3: a caveat quoted "prior-reviewer-request-signed-closure" with no column or row."""
    print("Testing that a cell of a records output is named by its column and record...")
    units = _parts(FDA_ANSWER, FDA_CONTRACT)
    where = {unit["id"]: unit["where"] for unit in units}
    by_path = {place["path"]: unit_id for unit_id, place in where.items()}
    key = by_path["records_to_request[3].record_id"]
    closure = by_path["records_to_request[3].supporting_record"]
    # The key column is the first declared column whose values are present, scalar and distinct:
    # record_id, not status. A key cell is named by its row's number, every other cell by its key.
    assert where[key] == {"path": "records_to_request[3].record_id", "column": "record_id", "row_number": 4}
    assert where[closure] == {
        "path": "records_to_request[3].supporting_record", "column": "supporting_record",
        "row": "prior-reviewer-request-signed-closure",
    }
    assert where[by_path["records_to_request[0].status"]]["row"] == "intake-acknowledgement"
    assert where[by_path["answer"]] == {"path": "answer"}

    # Every part but those two is supported by the register.
    checker = Checker(says={
        unit["id"]: {"register": ("supports", "")} for unit in units if unit["id"] not in (key, closure)
    })
    requirements, record = _assess(checker, FDA_ANSWER, contract=FDA_CONTRACT, evidence={"register": "..."})
    shown = requirements["claims_hold"]["shown"]
    assert shown == (
        f'{claims.SHOWN_UNSUPPORTED}: "prior-reviewer-request-signed-closure" (record_id, row 4); '
        '"Signed closure record for the exercise reviewer request" '
        '(supporting_record, prior-reviewer-request-signed-closure).'
    )
    assert "records_to_request" not in shown
    # The labels call and the evidence calls are given the same places, and the answer step is
    # still given the path with each finding.
    [labels] = checker.stage("completeness_claim_labels")
    assert labels["places"][key] == where[key] and labels["places"][closure] == where[closure]
    asked = {claim["id"]: claim.get("where") for payload in checker.stage("completeness_claim_evidence")
             for claim in payload["claims"]}
    assert asked[key] == where[key] and asked[closure] == where[closure]
    assert [finding["where"] for finding in claims.answer_findings(record["findings"])] == [where[key], where[closure]]
    print("Test passed!")


def test_rows_without_a_key_are_numbered_and_a_tables_first_column_has_its_row():
    print("Testing the rows of records without a key and the first column of a table...")
    # No column names each row apart: every cell is named by its row's number.
    rows = json.dumps({"rows": [{"status": "Open", "owner": "Quality"}, {"status": "Open", "owner": "Quality"}]})
    declared = {"outputs": [{"name": "rows", "kind": "records-v1", "columns": [{"name": "status"}, {"name": "owner"}]}]}
    assert [unit["where"] for unit in _parts(rows, declared)] == [
        {"path": "rows[0].status", "column": "status", "row_number": 1},
        {"path": "rows[0].owner", "column": "owner", "row_number": 1},
        {"path": "rows[1].status", "column": "status", "row_number": 2},
        {"path": "rows[1].owner", "column": "owner", "row_number": 2},
    ]
    # Without declared columns the first row's own order is read, and a flag is never a key.
    rows = json.dumps({"rows": [
        {"urgent": True, "case": "SC-000017", "risk": "high"}, {"urgent": False, "case": "SC-000034", "risk": "high"},
    ]})
    undeclared = {"outputs": [{"name": "rows", "kind": "records-v1"}]}
    assert [unit["where"] for unit in _parts(rows, undeclared)][:3] == [
        {"path": "rows[0].urgent", "column": "urgent", "row": "SC-000017"},
        {"path": "rows[0].case", "column": "case", "row_number": 1},
        {"path": "rows[0].risk", "column": "risk", "row": "SC-000017"},
    ]
    # A Markdown table's first column has its row's number; every other cell has the row's first cell.
    table = (
        "| Priority | Action |\n|---|---|\n"
        "| Highest | Close the reviewer request. |\n| High | File the inspection summary. |\n"
    )
    units = _parts(table)
    assert [(unit["text"], unit["where"]) for unit in units] == [
        ("Priority", {"table_header": True}), ("Action", {"table_header": True}),
        ("Highest", {"column": "Priority", "row_number": 1}),
        ("Close the reviewer request.", {"column": "Action", "row": "Highest"}),
        ("High", {"column": "Priority", "row_number": 2}),
        ("File the inspection summary.", {"column": "Action", "row": "High"}),
    ]
    checker = Checker(roles={"u1": ("heading", ()), "u2": ("heading", ())})
    requirements, _record = _assess(checker, table, evidence={"register": "..."})
    assert requirements["claims_hold"]["shown"] == (
        f'{claims.SHOWN_UNSUPPORTED}: "Highest" (Priority, row 1); '
        '"Close the reviewer request." (Action, Highest); "High" (Priority, row 2); and 1 more.'
    )
    print("Test passed!")


# ------------------------------------------------------------------------------------------
# The answer's own content is not a claim about the sources
# ------------------------------------------------------------------------------------------

ARMY_ANSWER = (
    "| Item | New accountable role |\n|---|---|\n"
    "| Convoy rehearsal | Battalion operations officer |\n"
    "| Fuel resupply plan | Support company commander |\n"
)
ARMY_REGISTER = "Convoy rehearsal: accountable role S3 section. Fuel resupply plan: accountable role S4 section."


def test_a_proposal_is_not_asked_of_the_sources():
    """ARMY-10 turn 3 and FDA-10 turn 3: what an answer proposes differs from its sources by design."""
    print("Testing that a proposal is not asked of the evidence...")
    by_text = {unit["text"]: unit["id"] for unit in _parts(ARMY_ANSWER)}
    proposed = [by_text["Battalion operations officer"], by_text["Support company commander"]]
    items = [by_text["Convoy rehearsal"], by_text["Fuel resupply plan"]]
    roles = {
        by_text["Item"]: ("heading", ()), by_text["New accountable role"]: ("heading", ()),
        **{unit_id: ("proposal", ()) for unit_id in proposed},
    }
    # The person asked for a new accountable role on each item: asked of the register, each new
    # role would be contradicted, as it was in run 18.
    says = {
        **{
            unit_id: {"register": ("contradicts", "Convoy rehearsal: accountable role S3 section.")}
            for unit_id in proposed
        },
        **{unit_id: {"register": ("supports", "")} for unit_id in items},
    }
    checker = Checker(roles, says)
    requirements, record = _assess(checker, ARMY_ANSWER, evidence={"register": ARMY_REGISTER})
    assert requirements["claims_hold"]["status"] == "satisfied" and record["findings"] == []
    assert checker.asked() == items
    assert record["counts"]["proposal_claim_count"] == 2 and record["counts"]["asked_claim_count"] == 2
    # A proposal that rests on nothing holds as it is, under the sources basis too: no call judges it.
    assert checker.stage("completeness_claim_conclusions") == []

    # FDA-10: the records the answer lists to request, none of which the register holds yet.
    units = _parts(FDA_ANSWER, FDA_CONTRACT)
    checker = Checker({unit["id"]: ("proposal", ()) for unit in units})
    requirements, record = _assess(
        checker, FDA_ANSWER, contract=FDA_CONTRACT,
        evidence={"register": "No signed closure record exists for the reviewer request."},
    )
    assert requirements["claims_hold"]["status"] == "satisfied" and record["findings"] == []
    assert checker.stage("completeness_claim_evidence") == [] and record["counts"]["asked_claim_count"] == 0
    print("Test passed!")


def test_a_conclusion_is_still_asked_and_a_source_can_say_otherwise():
    print("Testing that a conclusion is still asked of the evidence...")
    answer = "The convoy rehearsal is still open. So it cannot close this week."
    checker = Checker(
        roles={"u2": ("conclusion", ("u1",))},
        says={
            "u1": {"register": ("supports", "")},
            "u2": {"register": ("contradicts", "The rehearsal closes on Friday.")},
        },
    )
    requirements, record = _assess(checker, answer, evidence={"register": "..."})
    assert checker.asked() == ["u1", "u2"]
    held = requirements["claims_hold"]
    assert held["status"] == "conflicting" and "shown" not in held
    assert held["differences"] == [
        'The answer says "So it cannot close this week."; a source says "The rehearsal closes on Friday.".',
    ]
    assert [finding["kind"] for finding in record["findings"]] == ["contradicted"]
    print("Test passed!")


def test_a_proposals_judgment_stands_while_it_and_its_reasons_are_unchanged():
    print("Testing that a proposal keeps its judgment in the next check...")
    first = "The convoy rehearsal is still open. Assign it to the battalion operations officer."
    roles = {"u2": ("proposal", ("u1",)), "u3": ("proposal", ())}
    says = {"u1": {"register": ("supports", "")}}
    checker = Checker(roles, says)
    _requirements, record = _assess(checker, first, evidence={"register": "..."})
    assert len(checker.stage("completeness_claim_conclusions")) == 1 and checker.asked() == ["u1"]
    # The answer written again keeps both sentences and adds a proposal that rests on nothing.
    again = Checker(roles, says)
    requirements, record = _assess(
        again, f"{first} Confirm the range booking first.", evidence={"register": "..."}, saved=record,
    )
    assert requirements["claims_hold"]["status"] == "satisfied" and record["findings"] == []
    # The source claim keeps its verdict and the proposal its judgment: neither is asked again.
    assert again.stage("completeness_claim_evidence") == [] and again.stage("completeness_claim_conclusions") == []
    assert record["counts"]["carried_claim_count"] == 1
    print("Test passed!")


REGISTER = {
    "kind": "records-v1",
    "completeness": {"status": "complete", "expected_count": 20, "actual_count": 20},
    "columns": ["record_id", "status"],
    "value": [{"record_id": f"R-{number:02d}", "status": "matched"} for number in range(1, 21)],
}
TRE_ANSWER = "All 20 records are matched. Reconciliation CSV: a 20-record reconciliation register."
TRE_RECORD = {
    "record": "Every step of this run's approved plan, in order.",
    "steps": [
        {"step_id": "reconcile", "capability_id": "tabular_analyze", "state": "completed"},
        {"step_id": "answer", "capability_id": "compose", "state": "this_step",
         "reads": [{"piece": "register"}]},
        {"step_id": "export", "capability_id": "render_file", "state": claims.STATE_BEFORE_DELIVERY,
         "reads": [{"piece": "register"}], "makes_file": {"file_name": "register.csv", "output_format": "csv"}},
    ],
    "files": [],
}


def test_a_work_statement_is_asked_with_the_runs_record_and_the_results_the_step_reads():
    """TRE-10 turn 4: "Reconciliation CSV: a 20-record register" describes the run's own export."""
    print("Testing what a statement about the run's work is asked with...")
    evidence = {"register": REGISTER, "user_provided_content": "Reconcile the register and export it as a CSV."}
    roles = {"u2": ("work", ())}
    says = {"u1": {"register": ("supports", "")}, "u2": {claims.RUN_RECORD_PIECE: ("supports", "")}}
    for results in (("register",), ("register", "absent", claims.RUN_RECORD_PIECE)):
        checker = Checker(roles, says)
        requirements, record = _assess(checker, TRE_ANSWER, evidence=evidence, run_record=TRE_RECORD, results=results)
        assert requirements["claims_hold"]["status"] == "satisfied" and record["findings"] == []
        # A name that is no piece of the evidence, or is the record itself, adds nothing.
        assert [
            (sorted(payload["evidence"]), [claim["id"] for claim in payload["claims"]])
            for payload in checker.stage("completeness_claim_evidence")
        ] == [(["register", "user_provided_content"], ["u1"]), (["register", claims.RUN_RECORD_PIECE], ["u2"])]
        [work] = [
            payload for payload in checker.stage("completeness_claim_evidence") if payload["claims"][0]["id"] == "u2"
        ]
        assert work["evidence"]["register"] == REGISTER and work["evidence"][claims.RUN_RECORD_PIECE] == TRE_RECORD
    # Without the run's record it is asked with the results alone.
    checker = Checker(roles, {"u1": {"register": ("supports", "")}, "u2": {"register": ("supports", "")}})
    _requirements, record = _assess(checker, TRE_ANSWER, evidence=evidence, results=("register",))
    assert record["findings"] == []
    assert checker.stage("completeness_claim_evidence")[1]["evidence"] == {"register": REGISTER}
    # A contradiction that names no step and field of the record is one the record does not state
    # (from 1.0.262): the statement is left unconfirmed, and no difference is shown.
    checker = Checker(roles, {
        "u1": {"register": ("supports", "")}, "u2": {claims.RUN_RECORD_PIECE: ("contradicts", "")},
    })
    requirements, _record = _assess(
        checker, TRE_ANSWER, evidence=evidence, run_record=TRE_RECORD, results=("register",),
    )
    assert "differences" not in requirements["claims_hold"]
    assert requirements["claims_hold"]["shown"].startswith(claims.SHOWN_UNSUPPORTED_WORK)
    print("Test passed!")


def test_the_runs_record_names_what_each_step_reads_and_the_file_it_makes(initialized_application):
    print("Testing the reads and files of the run's record...")
    composition = importlib.import_module("functions_orchestration_composition")
    earlier = {
        "version": "orchestration-input-binding-v1", "step_id": None, "output_name": None,
        "existing_result": "result-earlier",
    }

    class Context:
        plan_steps = [
            {"step_id": "reconcile", "capability_id": "tabular_analyze", "role": "reason",
             "inputs": {"prior": {"binding": earlier}}},
            {"step_id": "answer", "capability_id": "compose", "role": "reason", "inputs": {
                "register": {"binding": input_binding("reconcile", "register")}, "prior": {"binding": earlier},
            }},
            {"step_id": "export", "capability_id": "render_file", "role": "render",
             "arguments": {"file_name": "register.csv", "output_format": "csv", "profile": "tabular_records_v1"},
             "inputs": {"source": {"binding": input_binding("reconcile", "register")}}},
        ]
        task_results = {"reconcile": object()}
        failures = []
        artifacts = []

    step = Context.plan_steps[1]
    # The answer step's inputs that are pieces of the check, by what they are bound to.
    pieces = composition._input_pieces(step, {"register": REGISTER, "prior": "..."})
    assert pieces == {("step", "reconcile", "register"): "register", ("existing", "result-earlier", None): "prior"}
    assert composition._input_pieces(step, {"register": REGISTER}) == {("step", "reconcile", "register"): "register"}
    record = composition._run_record(step, Context, pieces=pieces)
    # A step that reads the same result as the answer step names it as that piece, and a render
    # step names the file it makes before it runs.
    assert [
        (entry["step_id"], entry["state"], entry.get("reads"), entry.get("makes_file")) for entry in record["steps"]
    ] == [
        ("reconcile", "completed", [{"piece": "prior"}], None),
        ("answer", "this_step", [{"piece": "register"}, {"piece": "prior"}], None),
        ("export", claims.STATE_BEFORE_DELIVERY, [{"piece": "register"}],
         {"file_name": "register.csv", "output_format": "csv"}),
    ]
    assert record["files"] == [{"file_name": "register.csv", "output_format": "csv", "made_by": "export"}]
    # Without the pieces, another step's output is named by that step and output, and a result an
    # earlier turn made is marked as one.
    record = composition._run_record(step, Context)
    assert record["steps"][0]["reads"] == [{"earlier_turn_result": True}]
    assert record["steps"][2]["reads"] == [{"step_id": "reconcile", "output_name": "register"}]
    print("Test passed!")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
