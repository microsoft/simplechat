#!/usr/bin/env python3
# test_orchestration_answer_redesign.py
"""
Functional test for the answer redesign: corrections from the check's findings, every part of
the answer labeled, and the answer step in as many calls as its inputs need.
Version: 1.0.201
Implemented in: 1.0.8; every finding back to the answer step and the parts numbered by the
server in 1.0.51; a contradicted claim delivered with the difference stated in 1.0.83; the only
answer check, with no setting, in 1.0.201

This test ensures that every finding of the check goes back to the answer step, which has the
evidence as its inputs, with what the check found in the answer's own words (a contradiction
with the source's wording, a conclusion with the claims it rests on), that each finding counts
once, that a requested item no part of the answer addresses sends the answer step back to its
inputs for it, that a finding that comes back unchanged ends the corrections, that a claim keeps
its verdict only while its wording and the evidence are unchanged, that the server numbers every
part of the answer and each is labeled, a labels reply that leaves one out being asked once
more, that an answer whose inputs do not fit one call is written from statements gathered in as
many calls as they need while the check asks the original inputs, that a rewrite of a text
answer replies with the object {"candidate": text}, that a claim no input supports is delivered
with the caveat and one an input contradicts with the difference stated, that image tokens are
read where their author wrote them, and that every new log field reaches telemetry as its value
(loop proposal, sections 6.4 to 6.7 and items 14, 25, 26, 51 and 73).
"""
import hashlib
import importlib
import json
import os
import re
import sys
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT, import_app_module, real_module_values  # noqa: E402
from test_orchestration_dependency_runtime import (  # noqa: E402,F401
    binding, compose, execute, runtime, source_input,
)

sys.path.insert(0, str(APP_ROOT))

claims = importlib.import_module("functions_claim_check")
completeness = importlib.import_module("functions_task_completeness")
gathering = importlib.import_module("functions_answer_gathering")
result_contracts = importlib.import_module("functions_orchestration_result_contracts")

SIGNED = "The contract was signed on 3 March."
SUPPLIER = "The supplier is Fabrikam."
VALUE = "The contract is worth 120,000 euros."
IN_FORCE = "So the contract is in force."
NAMED = "The memo names Contoso as the supplier."
CONTOSO = "The supplier is Contoso."
NO_VALUE = "The files do not state what the contract is worth."
NOTHING_MORE = "The files state nothing more."
STRAY = "Ask me if you need the full file."
HEADING = "Contract"
EVIDENCE = {
    "contract_file": "Signed on 3 March. The supplier is to be confirmed.",
    "memo": "The supplier is Contoso.",
}
REQUEST = "When was the contract signed? Who is the supplier? What is it worth?"
# The planner's instruction travels with the person's request; the items are listed from the request.
INSTRUCTION = {
    "instruction": "Say when the contract was signed, who the supplier is and what it is worth.",
    "approved_request": REQUEST,
}
CONTRACT = {"knowledge_basis": "sources", "generation_policy": "Write a short answer."}
# What the check lists the request as asking for, each naming the part of the request it is
# from. The server numbers them i1 to i3.
ITEMS = (
    {"what": "When the contract was signed", "request_parts": ["r1"]},
    {"what": "Who the supplier is", "request_parts": ["r2"]},
    {"what": "What the contract is worth", "request_parts": ["r3"]},
)
# Each claim the answers below can make: its kind, the items it addresses, the claims it rests
# on, and what the evidence says of it.
CLAIMS = {
    SIGNED: {"kind": "source", "addresses": ["i1"], "evidence": ("contract_file", "supports")},
    SUPPLIER: {"kind": "source", "addresses": ["i2"], "evidence": ("memo", "contradicts")},
    VALUE: {"kind": "source", "addresses": ["i3"]},
    IN_FORCE: {"kind": "conclusion", "addresses": [], "rests_on": [SIGNED]},
    NAMED: {"kind": "source", "addresses": ["i2"], "evidence": ("memo", "supports")},
    CONTOSO: {"kind": "source", "addresses": ["i2"], "evidence": ("memo", "supports")},
    NO_VALUE: {"kind": "absence", "addresses": ["i3"]},
    NOTHING_MORE: {"kind": "absence", "addresses": []},
}
# The parts of an answer that are not claims, by their role.
PARTS = {STRAY: "address", HEADING: "heading"}
POLICY = completeness.completeness_policy({}, "chat_orchestration")
MEASURED = "[ORCHESTRATION_EXECUTOR] Answer check measured."
DELIVERED = "[ORCHESTRATION_EXECUTOR] Answer delivered with unmet requirements stated."


def _source(*parts):
    """The text of a file of the application, read and closed."""
    with open(os.path.join(str(APP_ROOT), *parts), encoding="utf-8") as handle:
        return handle.read()


def _telemetry(message, extra):
    """The properties the production telemetry filter sends for one record."""
    return real_module_values("functions_appinsights")["_build_logger_extra"](message, extra)


def _sent_as_values(message, extra):
    """Each field of a record as telemetry receives it: its value, never a length or a flag."""
    properties = _telemetry(message, extra)
    return {key: properties.get(f"sc_{key}") for key in extra}


def _refused():
    error = RuntimeError("The request does not fit the model's input budget.")
    error.audit = {"decision": "refused"}
    return error


def _units(marked):
    """The text of each part a labels call was given, by its id, as the server numbered them."""
    units, _marked = claims.number_answer(re.sub(r"⟦u\d+⟧", "", marked))
    return {unit["id"]: unit["text"] for unit in units}


def _label(text, ids):
    if text in PARTS:
        return {"role": PARTS[text], "addresses": [], "rests_on": []}
    claim = CLAIMS[text]
    return {
        "role": claim["kind"], "addresses": claim["addresses"],
        "rests_on": [ids[other] for other in claim.get("rests_on", ()) if other in ids],
    }


class Checker:
    """The answer check's model calls, answered from the claims this test defines."""

    def __init__(self, *, items=ITEMS, follows=False, corrections=None, unlabeled=0):
        self.items = items
        self.follows = follows
        self.corrections = dict(corrections or {})
        # How many labels replies leave out the last part they were asked to label.
        self.unlabeled = unlabeled
        self.calls = []

    def __call__(self, messages, stage, *, response_format=None, copies=None):
        payload = json.loads(messages[-1]["content"])
        self.calls.append((stage, payload))
        if stage == "completeness_claim_items":
            return json.dumps({"items": [dict(item) for item in self.items]})
        if stage == "completeness_claim_labels":
            texts = _units(payload["answer"])
            ids = {text: unit_id for unit_id, text in texts.items()}
            labeled = list(payload["label"])
            if self.unlabeled:
                self.unlabeled -= 1
                labeled = labeled[:-1]
            return json.dumps({"labels": {unit_id: _label(texts[unit_id], ids) for unit_id in labeled}, "person_only": []})
        if stage == "completeness_claim_evidence":
            verdicts = {}
            for claim in payload["claims"]:
                piece, verdict = CLAIMS[claim["text"]].get("evidence", ("", "silent"))
                if piece not in payload["evidence"]:
                    piece, verdict = "", "silent"
                verdicts[claim["id"]] = {
                    "verdict": verdict, "piece": piece,
                    "wording": EVIDENCE[piece] if verdict == "contradicts" else "",
                }
            return json.dumps({"verdicts": verdicts})
        if stage == "completeness_claim_conclusions":
            return json.dumps({"conclusions": {
                item["id"]: {"follows": self.follows, "reason": "" if self.follows else "It does not follow."}
                for item in payload["conclusions"]
            }})
        if stage == "completeness_correct":
            return self.corrections[payload["candidate"]]
        raise AssertionError(f"Unexpected stage {stage}")

    def stages(self):
        return [stage for stage, _payload in self.calls]

    def payloads(self, stage):
        return [payload for called, payload in self.calls if called == stage]


def _check(answer, model, *, policy=POLICY, evidence=EVIDENCE, answer_again=None, validate=None, diagnostics=None):
    return completeness.check_and_correct(
        answer, instruction=INSTRUCTION, contract=CONTRACT, evidence=evidence, policy=policy, invoke=model,
        validate=validate or (lambda candidate: []), answer_again=answer_again,
        on_diagnostic=diagnostics.append if diagnostics is not None else None,
    )


def test_every_finding_goes_back_to_the_answer_step_with_what_the_check_found():
    print("Testing that the answer step is given every finding...")
    answer = " ".join((SIGNED, SUPPLIER, VALUE, IN_FORCE))
    again = " ".join((SIGNED, NAMED, NO_VALUE))
    model = Checker()
    given = []

    def answer_again(current, findings):
        given.append((current, findings))
        return again

    result, state = _check(answer, model, answer_again=answer_again)
    assert result == again and state["status"] == "complete" and state["corrections"] == 1
    assert state["correction_actors"] == ["answer"]
    assert model.stages() == [
        "completeness_claim_items", "completeness_claim_labels", "completeness_claim_evidence",
        "completeness_claim_conclusions", "completeness_claim_labels", "completeness_claim_evidence",
    ]
    # The answer step, whose inputs are the evidence, is given each finding in the answer's own
    # words: a contradiction with the source's wording and the piece it is in, a conclusion with
    # the claims it rests on (from 1.0.51; before, an edit that was given no evidence). Each
    # finding counts once: the items those claims address are not also missing.
    assert given == [(answer, [
        {"kind": "contradicted", "sentence": SUPPLIER, "source_wording": EVIDENCE["memo"], "pieces": ["memo"]},
        {"kind": "unsupported", "sentence": VALUE},
        {"kind": "does_not_follow", "sentence": IN_FORCE, "rests_on": [SIGNED], "why": "It does not follow."},
    ])]
    # The answer written again is labeled against the same items, and only its new claims are asked about.
    assert [item["id"] for item in model.payloads("completeness_claim_labels")[1]["items"]] == ["i1", "i2", "i3"]
    assert [claim["text"] for claim in model.payloads("completeness_claim_evidence")[1]["claims"]] == [NAMED, NO_VALUE]
    assert state["claim_counts"]["carried_claim_count"] == 1 and state["claim_counts"]["asked_claim_count"] == 2
    measures = completeness.check_measures(state)
    assert {key: measures[key] for key in (
        "checked_by_claims", "check_status", "check_count", "semantic_check_count", "correction_count",
        "whole_answer_call_count", "items_call_count", "labels_call_count", "evidence_call_count",
        "conclusion_call_count", "check_call_count", "correction_call_count", "answer_correction_count",
        "format_correction_count", "rewrite_correction_count", "requirement_satisfied_count",
        "contradicted_finding_count", "unsupported_finding_count", "missing_finding_count",
    )} == {
        "checked_by_claims": True, "check_status": "complete", "check_count": 2, "semantic_check_count": 2,
        "correction_count": 1, "whole_answer_call_count": 0, "items_call_count": 1, "labels_call_count": 2,
        "evidence_call_count": 2, "conclusion_call_count": 1, "check_call_count": 6, "correction_call_count": 0,
        "answer_correction_count": 1, "format_correction_count": 0, "rewrite_correction_count": 0,
        "requirement_satisfied_count": 4, "contradicted_finding_count": 0, "unsupported_finding_count": 0,
        "missing_finding_count": 0,
    }
    # An answer written again that changes nothing ends the corrections.
    _result, state = _check(answer, Checker(), answer_again=lambda current, findings: current)
    assert state["status"] == "incomplete" and state["reason_code"] == "completeness_no_progress"
    print("Test passed!")


def test_a_requested_item_no_part_addresses_sends_the_answer_step_back_to_its_inputs():
    print("Testing that a missing item goes back to the answer step...")
    answer = " ".join((SIGNED, NO_VALUE))
    again = " ".join((SIGNED, CONTOSO, NO_VALUE))
    model = Checker()
    given = []

    def answer_again(current, findings):
        given.append((current, findings))
        return again

    result, state = _check(answer, model, answer_again=answer_again)
    assert result == again and state["status"] == "complete" and state["correction_actors"] == ["answer"]
    # The item in the check's words, and what the person asked in their own.
    assert given == [(answer, [{"kind": "missing", "requested_item": "Who the supplier is", "asked": "Who is the supplier?"}])]
    # The claims it kept keep their verdicts: only the new sentence is asked about.
    assert [claim["text"] for claim in model.payloads("completeness_claim_evidence")[-1]["claims"]] == [CONTOSO]
    assert completeness.check_measures(state)["answer_correction_count"] == 1

    # Without an answer step to send it back to, the finding is stated with the answer.
    result, state = _check(answer, Checker())
    assert result == answer and state["status"] == "incomplete" and state["corrections"] == 0
    assert state["reason_code"] == "completeness_requirements_unmet"
    assert completeness.answer_deliverable_with_gaps(state)
    print("Test passed!")


def test_a_finding_that_comes_back_unchanged_ends_the_corrections():
    print("Testing that a repeated finding ends the corrections...")
    answer = " ".join((SIGNED, CONTOSO, VALUE))
    again = " ".join((SIGNED, CONTOSO, VALUE, NOTHING_MORE))
    result, state = _check(answer, Checker(), answer_again=lambda current, findings: again)
    assert result == again and state["status"] == "incomplete"
    assert state["reason_code"] == completeness.CORRECTION_REPEATED and state["repeated_finding_count"] == 1
    # The allowance was two corrections: the second would have been given the same finding.
    assert state["corrections"] == 1 and state["policy"]["max_corrections"] == 2
    assert completeness.check_measures(state)["repeated_finding_count"] == 1

    # The same holds for an item the answer step was sent back for.
    answer = " ".join((SIGNED, NO_VALUE))
    _result, state = _check(
        answer, Checker(), answer_again=lambda current, findings: " ".join((SIGNED, NO_VALUE, NOTHING_MORE)),
    )
    assert state["reason_code"] == completeness.CORRECTION_REPEATED and state["corrections"] == 1
    print("Test passed!")


def test_a_retained_final_answer_reports_its_findings_and_is_not_written_again():
    print("Testing the check of an answer that cannot be corrected...")

    def forbidden(current, findings):
        raise AssertionError("A retained final answer is never written again.")

    answer = " ".join((SIGNED, VALUE))
    model = Checker()
    result, state = _check(answer, model, policy={**POLICY, "max_corrections": 0}, answer_again=forbidden)
    assert result == answer and state["status"] == "incomplete" and state["corrections"] == 0
    assert "completeness_correct" not in model.stages()
    assert [
        (finding["kind"], finding.get("sentence") or finding.get("requested_item"))
        for finding in state["claim_findings"]
    ] == [("unsupported", VALUE), ("missing", "Who the supplier is")]
    # A claim no piece supports and an item nothing addresses are delivered with the caveat
    # naming them (from 1.0.51), and a claim a source contradicts with the difference stated
    # (from 1.0.83; before, it withheld the answer).
    assert completeness.answer_deliverable_with_gaps(state)
    _result, state = _check(
        " ".join((SIGNED, SUPPLIER, VALUE)), Checker(), policy={**POLICY, "max_corrections": 0},
    )
    assert state["status"] == "incomplete" and completeness.answer_deliverable_with_gaps(state)
    [claims_hold] = [item for item in state["requirements"] if item["status"] == "conflicting"]
    assert claims_hold["differences"] == [f'The answer says "{SUPPLIER}"; a source says "{EVIDENCE["memo"]}".']
    # This is the policy the check of a retained final answer runs under.
    assert (
        "policy = {**completeness_policy(settings, 'chat_orchestration'), 'max_corrections': 0}"
        in _source("functions_orchestration_composition.py")
    )
    print("Test passed!")


def test_a_broken_format_is_corrected_as_before_with_all_the_evidence():
    print("Testing the correction of a format...")
    answer = "Not the declared format."
    fixed = " ".join((SIGNED, CONTOSO, NO_VALUE))
    model = Checker(corrections={answer: fixed})
    result, state = _check(
        answer, model, validate=lambda candidate: ["The declared output format is invalid."] if candidate == answer else [],
    )
    assert result == fixed and state["status"] == "complete" and state["correction_actors"] == ["format"]
    [correction] = model.payloads("completeness_correct")
    assert model.stages()[0] == "completeness_correct"
    assert correction["evidence"] == EVIDENCE
    assert correction["deficiencies"] == ["The declared output format is invalid."]
    assert "findings" not in correction and "claim_findings" not in correction
    print("Test passed!")


def test_every_part_of_the_answer_is_numbered_by_the_server_and_labeled():
    print("Testing that every part of an answer is labeled...")
    # The server finds the parts by the grammar of Markdown; a token that places a chart or an
    # image is a part of its own, which is labeled as placed. Nothing is copied by a model.
    text = (
        f"## {HEADING}\n1. {SIGNED}\n2. {CONTOSO}\n[[image:asset_1]]\n"
        "![The signed page](asset:photo_1.png)\n[[chart:totals]]\n"
    )
    units, _marked = claims.number_answer(text)
    assert [(unit["id"], unit["text"], unit.get("placed")) for unit in units] == [
        ("u1", HEADING, None), ("u2", SIGNED, None), ("u3", CONTOSO, None), ("u4", "[[image:asset_1]]", "image"),
        ("u5", "![The signed page](asset:photo_1.png)", "image"), ("u6", "[[chart:totals]]", "chart"),
    ]
    # In records and JSON outputs each value is a part, with its path; keys, punctuation and
    # nulls are structure.
    value = json.dumps({"rows": [{"region": "North", "total": 1200, "note": None, "closed": True}]})
    units, _marked = claims.number_answer(value, json_text=True)
    assert [(unit["text"], unit["where"]) for unit in units] == [
        ("North", {"path": "rows[0].region"}), ("1200", {"path": "rows[0].total"}),
        ("true", {"path": "rows[0].closed"}),
    ]

    # Each part is labeled; one that is not a claim is labeled by its own role.
    answer = " ".join((SIGNED, CONTOSO, NO_VALUE, STRAY))
    model = Checker()
    _result, state = _check(answer, model)
    assert state["status"] == "complete" and state["claim_findings"] == []
    assert model.payloads("completeness_claim_labels")[0]["label"] == ["u1", "u2", "u3", "u4"]
    assert state["claim_counts"]["claim_count"] == 3 and state["claim_counts"]["part_count"] == 1
    # A labels reply that leaves a part out is asked once more with the rule it broke; the
    # items listed before it are not listed again.
    model = Checker(unlabeled=1)
    _result, state = _check(answer, model)
    assert state["status"] == "complete"
    assert model.stages() == [
        "completeness_claim_items", "completeness_claim_labels", "completeness_claim_labels",
        "completeness_claim_evidence",
    ]
    assert model.payloads("completeness_claim_labels")[1]["problem"] == {
        "rule": "labels_incomplete", "explanation": claims.REPLY_PROBLEMS["labels_incomplete"],
    }
    # Left out again, the check cannot be made, and the log says why.
    diagnostics = []
    _result, state = _check(answer, Checker(unlabeled=2), diagnostics=diagnostics)
    assert state["status"] == "verification_unavailable" and state["reason_code"] == "completeness_report_invalid"
    assert [diagnostic.get("validation_rule") for diagnostic in diagnostics] == ["labels_incomplete"] * 2
    print("Test passed!")


def test_evidence_that_does_not_fit_one_call_is_divided_by_its_structure():
    print("Testing the division of evidence into calls...")
    assert claims.divide("alpha beta\ngamma delta") == ("alpha beta\n", "gamma delta")
    assert claims.divide([1, 2, 3]) == ([1], [2, 3])
    # An object divides its largest member; the members that describe it go with both parts.
    assert claims.divide({"kind": "text", "value": "one two three four"}) == (
        {"kind": "text", "value": "one two "}, {"kind": "text", "value": "three four"},
    )
    assert claims.divide(7) is None and claims.divide("") is None and claims.divide("x") is None

    report = "\n".join(f"Line {index} of the report." for index in range(8))
    fitted = []

    def ask(group, origins):
        if len(group) > 1 or any(len(json.dumps(value)) > 60 for value in group.values()):
            raise _refused()
        fitted.append((group, origins))
        return sorted(group)

    answers, part_of = claims.ask_by_groups({"memo": "Short.", "report": report}, ask)
    names = [name for names, _answer in answers for name in names]
    assert names[0] == "memo" and all(name.startswith("report (part ") for name in names[1:])
    assert set(names[1:]) <= set(part_of) and set(part_of.values()) == {"report"}
    # Nothing is left out: the parts asked, in order, are the whole report.
    assert "".join(group[name] for group, _origins in fitted for name in group if name != "memo") == report
    assert all(origins[name] == "report" for group, origins in fitted for name in group if name != "memo")
    # One piece that does not fit and cannot be divided ends the check with the call's own error.
    with pytest.raises(RuntimeError):
        claims.ask_by_groups({"total": 12345}, lambda group, origins: (_ for _ in ()).throw(_refused()))
    # A ceiling of calls reached is not a refusal for size: dividing would only need more calls.
    assert claims.budget_refused(_refused())
    assert claims.budget_refused(claims.ClaimCheckError(
        "completeness_context_limit", details={"context_limit_rule": claims.LIMIT_INPUT},
    ))
    assert not claims.budget_refused(claims.ClaimCheckError(
        "completeness_context_limit", details={"context_limit_rule": claims.LIMIT_CALLS},
    ))
    assert not claims.budget_refused(RuntimeError("Another failure."))
    print("Test passed!")


def test_a_check_that_would_need_more_calls_than_it_may_make_says_so():
    print("Testing the ceiling of evidence calls...")
    evidence = {f"piece_{index}": "Nothing that bears on it." for index in range(claims.MAX_EVIDENCE_CALLS + 2)}

    class Narrow(Checker):
        def __call__(self, messages, stage, **options):
            if stage == "completeness_claim_evidence" and len(json.loads(messages[-1]["content"])["evidence"]) > 1:
                raise _refused()
            return super().__call__(messages, stage, **options)

    diagnostics = []
    _result, state = _check(" ".join((SIGNED, NO_VALUE)), Narrow(), evidence=evidence, diagnostics=diagnostics)
    assert state["status"] == "verification_unavailable" and state["reason_code"] == "completeness_context_limit"
    # Calls refused for their size were not sent and are not counted.
    assert state["call_counts"]["completeness_claim_evidence"] == claims.MAX_EVIDENCE_CALLS
    [diagnostic] = diagnostics
    assert diagnostic["validation_rule"] == claims.LIMIT_CALLS
    assert _sent_as_values(
        "[ORCHESTRATION_EXECUTOR] Task completeness verification unavailable.",
        {"validation_rule": diagnostic["validation_rule"], "validation_code": diagnostic["validation_code"]},
    ) == {"validation_rule": "evidence_call_limit", "validation_code": "completeness_verification_unavailable"}
    print("Test passed!")


def test_a_claim_keeps_its_verdict_only_while_its_wording_and_the_evidence_are_unchanged():
    print("Testing the verdicts carried across a correction...")
    _requirements, record = claims.assess_claims(
        " ".join((SIGNED, VALUE)), instruction=INSTRUCTION, contract=CONTRACT, evidence=EVIDENCE, invoke=Checker(),
    )
    items = record["items"]
    again = Checker()
    _requirements, carried = claims.assess_claims(
        " ".join((SIGNED, CONTOSO)), instruction=INSTRUCTION, contract=CONTRACT, evidence=EVIDENCE,
        invoke=again, saved=record, items=items,
    )
    assert carried["counts"]["carried_claim_count"] == 1 and carried["counts"]["asked_claim_count"] == 1
    assert [claim["text"] for claim in again.payloads("completeness_claim_evidence")[0]["claims"]] == [CONTOSO]
    # The items are given, not listed again.
    assert "completeness_claim_items" not in again.stages()
    # Evidence that changed asks every claim again.
    changed = {**EVIDENCE, "memo": "The supplier is Contoso from 1 April."}
    _requirements, fresh = claims.assess_claims(
        " ".join((SIGNED, CONTOSO)), instruction=INSTRUCTION, contract=CONTRACT, evidence=changed,
        invoke=Checker(), saved=record, items=items,
    )
    assert fresh["counts"]["carried_claim_count"] == 0

    # A wording an earlier check held twice is asked again; a conclusion that rests on the same
    # claims keeps its verdict and the judgement that it follows. From check version 12 a verdict
    # set is kept by the pieces its call held, by digest.
    verdict = {"verdict": "supports", "piece": "contract_file", "wording": ""}
    prior = {
        "version": claims.CLAIM_CHECK_VERSION, "claims": [
            {"id": "u1", "text": SIGNED, "kind": "source", "rests_on": []},
            {"id": "u2", "text": SIGNED, "kind": "source", "rests_on": []},
            {"id": "u3", "text": IN_FORCE, "kind": "conclusion", "rests_on": ["u1"]},
        ],
        "verdicts": [{
            "verdicts": {"u1": verdict, "u2": verdict, "u3": {**verdict, "verdict": "silent"}},
            "pieces": {"contract_file": "digest"},
        }],
        "conclusions": {"u3": {"follows": True, "reason": ""}},
    }
    now = [
        {"id": "u1", "text": SIGNED, "kind": "source", "rests_on": []},
        {"id": "u2", "text": IN_FORCE, "kind": "conclusion", "rests_on": ["u1"]},
    ]
    sets, conclusions = claims.carried_verdicts(prior, now, {"contract_file": "digest", "memo": "new"})
    assert sets == [{"verdicts": {"u2": {**verdict, "verdict": "silent"}}, "pieces": {"contract_file": "digest"}}]
    assert conclusions == {"u2": {"follows": True, "reason": ""}}
    # A piece of the call that changed, or that is no longer given, keeps nothing of that call.
    assert claims.carried_verdicts(prior, now, {"contract_file": "another digest"}) == ([], {})
    assert claims.carried_verdicts(prior, now, {"memo": "new"}) == ([], {})
    # A piece the answer step names otherwise is found by its digest, and the verdict names it so.
    renamed, _conclusions = claims.carried_verdicts(prior, now, {"contract": "digest"})
    assert renamed == [{"verdicts": {"u2": {**verdict, "verdict": "silent", "piece": "contract"}},
                        "pieces": {"contract": "digest"}}]
    # Two pieces that hold the same content leave the earlier name unmatched: nothing is kept.
    assert claims.carried_verdicts(prior, now, {"a": "digest", "b": "digest"}) == ([], {})
    # A record an earlier version of the check saved carries nothing.
    assert claims.carried_verdicts(
        {**prior, "version": claims.CLAIM_CHECK_VERSION - 1}, now, {"contract_file": "digest"},
    ) == ([], {})
    print("Test passed!")


def test_statements_name_their_input_and_cite_only_what_it_holds():
    print("Testing the statements a gathering call returns...")
    group = {"memo": {"kind": "markdown-v1", "value": CONTOSO}}
    reply = {"statements": [{"piece": "memo", "statement": "The memo names the supplier.", "citations": [CONTOSO, CONTOSO]}]}
    assert gathering.normalize_statements(json.dumps(reply), group) == [
        {"piece": "memo", "statement": "The memo names the supplier.", "citations": [CONTOSO]},
    ]
    for bad, rule in (
        ("not JSON", "not_json"), ({"statements": "none"}, "statements_required"),
        ({"statements": [{"piece": "memo", "statement": " ", "citations": []}]}, "statement_invalid"),
        ({"statements": [{"piece": "report", "statement": "A statement.", "citations": []}]}, "piece_unknown"),
        ({"statements": [{"piece": "memo", "statement": "A statement.", "citations": ["Fabrikam"]}]},
         "citation_not_in_piece"),
    ):
        with pytest.raises(gathering.StatementsError) as refused:
            gathering.normalize_statements(bad, group)
        assert refused.value.rule == rule and rule in gathering.GATHER_PROBLEMS
    print("Test passed!")


def test_inputs_are_gathered_in_as_many_calls_as_they_need():
    print("Testing the gathering of statements from inputs...")
    report = "\n".join(f"Line {index}: the report records routine work." for index in range(12))
    pieces = {"memo": {"kind": "markdown-v1", "value": CONTOSO}, "report": {"kind": "markdown-v1", "value": report}}
    sent = []

    def call(payload, names):
        if len(json.dumps(payload["pieces"])) > 300:
            raise _refused()
        sent.append(payload)
        return json.dumps({"statements": [
            {"piece": name, "statement": f"{name} was read.", "citations": []} for name in names
        ]})

    counts = {}
    statements = gathering.gather_statements(pieces, call, focus=["Who the supplier is"], counts=counts)
    names = [name for payload in sent for name in payload["pieces"]]
    assert "memo" in names and all(name == "memo" or name.startswith("report (part ") for name in names)
    # Every line of the report was in one call, once.
    assert "".join(
        payload["pieces"][name]["value"] for payload in sent for name in payload["pieces"] if name != "memo"
    ) == report
    # A statement from a part of an input is a statement of that input.
    assert {statement["piece"] for statement in statements} == {"memo", "report"}
    assert counts == {"calls": len(sent), "asked_again": 0, "divided": 1}
    assert all(payload["focus"] == ["Who the supplier is"] for payload in sent)

    # A reply that cannot be used is asked for once more, with the rule it broke.
    replies = iter(["not JSON", json.dumps({"statements": []})])
    asked = []

    def flaky(payload, names):
        asked.append(payload)
        return next(replies)

    counts = {}
    assert gathering.gather_statements({"memo": "Short."}, flaky, counts=counts) == []
    assert asked[1]["problem"] == {"rule": "not_json", "explanation": gathering.GATHER_PROBLEMS["not_json"]}
    assert counts["asked_again"] == 1 and counts["calls"] == 2
    with pytest.raises(result_contracts.ResultContractError) as refused:
        gathering.gather_statements({"memo": "Short."}, lambda payload, names: "not JSON")
    assert refused.value.code == "result_statements_invalid" and refused.value.rule == "not_json"
    # A writing that would need more calls than the check may make ends, as a code.
    with pytest.raises(result_contracts.ResultContractError) as limit:
        gathering.gather_statements(pieces, call, max_calls=1)
    assert limit.value.code == "result_gather_call_limit"
    # One input that does not fit and cannot be divided ends with the call's own refusal.
    with pytest.raises(RuntimeError):
        gathering.gather_statements({"total": 12345}, lambda payload, names: (_ for _ in ()).throw(_refused()))
    print("Test passed!")


FEE = "The renewal fee is 4,200 euros."
RENEWS = "The contract renews on 1 July."
WRONG_FEE = "The renewal fee is 5,000 euros."
FEE_ITEM = "The renewal fee"
RENEWS_ITEM = "The renewal date"
# The request of the runtime's turn: both items are listed from its one sentence, r1.
RUN_REQUEST = "Prepare the requested content."
STAGED_ITEMS = ({"what": FEE_ITEM, "request_parts": ["r1"]}, {"what": RENEWS_ITEM, "request_parts": ["r1"]})
STAGED_CLAIMS = {FEE: "i1", RENEWS: "i2", WRONG_FEE: "i1"}
# A claim and the fact that says otherwise, where an input states it.
STAGED_CONTRADICTIONS = {WRONG_FEE: FEE}


class StagedModel:
    """The content-generation endpoint of a run, answering each call by its stage."""

    def __init__(self, budget, answers, *, items=STAGED_ITEMS):
        self.model_metadata = budget
        self.output_tokens = 512
        self.provider = "openai"
        self.usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        self.answers = list(answers)
        self.items = items
        self.calls = []

    def __call__(self, messages, **kwargs):
        stage = kwargs.get("stage")
        metadata = kwargs.get("metadata") or {}
        payload = json.loads(messages[-1]["content"])
        self.calls.append((stage, payload, metadata))
        for key, value in (("prompt_tokens", 7), ("completion_tokens", 3), ("total_tokens", 10)):
            self.usage[key] += value
        if stage == "compose_gather":
            return json.dumps({"statements": [
                {"piece": name, "statement": f"The input states: {fact}", "citations": [fact]}
                for name, value in payload["pieces"].items() for fact in (FEE, RENEWS) if fact in json.dumps(value)
            ]})
        if stage == "orchestration_compose":
            answer = self.answers.pop(0)
            # A rewrite of a text answer replies with the object it is asked for (from 1.0.51).
            if metadata.get("response_format") == completeness.CANDIDATE_RESPONSE_FORMAT:
                return json.dumps({"candidate": answer})
            return answer
        if stage == "completeness_claim_items":
            return json.dumps({"items": [dict(item) for item in self.items]})
        if stage == "completeness_claim_labels":
            texts = _units(payload["answer"])
            return json.dumps({"labels": {
                unit_id: {"role": "source", "addresses": [STAGED_CLAIMS[texts[unit_id]]], "rests_on": []}
                for unit_id in payload["label"]
            }, "person_only": []})
        if stage == "completeness_claim_evidence":
            verdicts = {}
            for claim in payload["claims"]:
                stated = STAGED_CONTRADICTIONS.get(claim["text"])
                against = next((
                    name for name, value in payload["evidence"].items() if stated and stated in json.dumps(value)
                ), "")
                piece = against or next((
                    name for name, value in payload["evidence"].items() if claim["text"] in json.dumps(value)
                ), "")
                verdicts[claim["id"]] = {
                    "verdict": "contradicts" if against else "supports" if piece else "silent",
                    "piece": piece, "wording": stated if against else "",
                }
            return json.dumps({"verdicts": verdicts})
        raise AssertionError(f"Unexpected stage {stage}")

    def payloads(self, stage):
        return [payload for called, payload, _metadata in self.calls if called == stage]


def _record():
    """A record far larger than one call holds, with two facts in it."""
    lines = [f"Entry {index:05d}: routine maintenance was recorded for this day." for index in range(2400)]
    lines[600], lines[1900] = FEE, RENEWS
    return "\n".join(lines)


def _run(runtime, monkeypatch, record, answers, **model_options):
    """One run: a step that holds ``record``, and an answer step that reads it."""
    steps = [compose("upstream"), compose("answer", inputs={"facts": source_input("upstream", "answer")})]
    case = runtime.make(steps, final_response=binding("answer"), settings={
        "enable_chat_orchestration_completeness_check": True,
    })
    model = StagedModel(case.model.model_metadata, answers, **model_options)
    case.context.invoke_prompt = model
    case.context.prompt_token_usage = model.usage
    logs = []
    monkeypatch.setattr(
        runtime.composition, "log_event", lambda message, **kwargs: logs.append((message, kwargs.get("extra") or {})),
    )

    def run(step, context, **options):
        if step["step_id"] != "upstream":
            return runtime.composition.adapter_compose(step, context, **options)
        task = context.result_service.persist_task_result(
            producer=context.result_producer(step), role="reason", status="complete",
            outputs=[runtime.NamedOutput("answer", "markdown-v1", record, runtime.complete(1))],
            sources=[], origin="generated", guard_token=context.result_guard_token_for_step(step["step_id"]),
        )
        return runtime.schema.build_step_result(status="completed", task_result=task)

    result = execute(runtime, case, get_adapter=lambda capability: run)
    return result, model, logs


def _measured_fields(extra):
    """The fields of the measures record that are counts and codes of the check and the writing."""
    return {
        key: value for key, value in extra.items()
        if (key.endswith("_count") or key in ("checked_by_claims", "check_status", "reason_code", "retained_final_answer"))
        and value != ""
    }


def test_an_answer_whose_inputs_do_not_fit_one_call_is_written_from_gathered_statements(runtime, monkeypatch):
    print("Testing an answer written from more input than one call holds...")
    record = _record()
    first, second = FEE, f"{FEE} {RENEWS}"
    result, model, logs = _run(runtime, monkeypatch, record, [first, second])
    assert result["status"] == "completed", result
    assert result["message"] == second

    writes = model.payloads("orchestration_compose")
    gathers = model.payloads("compose_gather")
    assert len(writes) == 2
    # The record never went to one call: each answer was written from what was gathered from it.
    assert all("inputs" not in payload and payload["gathered_statements"] for payload in writes)
    assert all(statement["piece"] == "facts" for payload in writes for statement in payload["gathered_statements"])
    # The gathering calls of each writing held every part of the record once, named after it.
    for writing in ([payload for payload in gathers if "focus" not in payload],
                    [payload for payload in gathers if "focus" in payload]):
        names = [name for payload in writing for name in payload["pieces"]]
        assert names and all(name.startswith("facts (part ") for name in names)
        assert "".join(payload["pieces"][name]["value"] for payload in writing for name in payload["pieces"]) == record
    # The second writing was sent back for the item no part of the first addressed: it read the
    # record for it, was given the answer it rewrites with the finding, and a reply long enough
    # to hold it, which it gave as {"candidate": text}.
    assert all(payload["focus"] == [RENEWS_ITEM] for payload in gathers if "focus" in payload)
    assert writes[1]["previous_answer"] == first
    assert writes[1]["findings"] == [{"kind": "missing", "requested_item": RENEWS_ITEM, "asked": RUN_REQUEST}]
    assert "previous_answer" not in writes[0]
    write_metadata = [metadata for stage, _payload, metadata in model.calls if stage == "orchestration_compose"]
    assert "output_tokens" not in write_metadata[0] and write_metadata[1]["output_tokens"] > model.output_tokens
    assert "response_format" not in write_metadata[0]
    assert write_metadata[1]["response_format"] == completeness.CANDIDATE_RESPONSE_FORMAT

    # Each check asked the record itself, never the statements, and the second asked only
    # about the claim the first had not.
    checks = []
    for stage, payload, _metadata in model.calls:
        if stage == "completeness_claim_labels":
            checks.append([])
        elif stage == "completeness_claim_evidence":
            checks[-1].append(payload)
    assert len(checks) == 2
    for asked in checks:
        assert "".join(
            value["value"] for payload in asked for name, value in payload["evidence"].items() if name.startswith("facts")
        ) == record
    assert {claim["text"] for payload in checks[0] for claim in payload["claims"]} == {FEE}
    assert {claim["text"] for payload in checks[1] for claim in payload["claims"]} == {RENEWS}
    # The items were listed once, from the person's request.
    [items_call] = model.payloads("completeness_claim_items")
    assert items_call["request"] == f"⟦r1⟧{RUN_REQUEST}"

    # One record of what the check and the writing took, every field sent as its value.
    [measured] = [extra for message, extra in logs if message == MEASURED]
    assert {key: measured[key] for key in (
        "answer_write_count", "gather_round_count", "gather_call_count", "divided_input_count",
        "gathered_statement_count", "answer_correction_count", "items_call_count", "labels_call_count",
        "evidence_call_count", "carried_claim_count", "missing_finding_count", "check_status",
        "checked_by_claims", "retained_final_answer", "candidate_reply_asked_again_count",
    )} == {
        "answer_write_count": 2, "gather_round_count": 2, "gather_call_count": len(gathers),
        "divided_input_count": 2, "gathered_statement_count": 2, "answer_correction_count": 1,
        "items_call_count": 1, "labels_call_count": 2, "evidence_call_count": sum(len(asked) for asked in checks),
        "carried_claim_count": 1, "missing_finding_count": 0, "check_status": "complete",
        "checked_by_claims": True, "retained_final_answer": False, "candidate_reply_asked_again_count": 0,
    }
    fields = _measured_fields(measured)
    assert _sent_as_values(MEASURED, fields) == fields
    assert not [message for message, _extra in logs if message.endswith("Answer check did not pass.")]
    print("Test passed!")


def test_one_input_that_cannot_be_divided_ends_the_step_as_too_large(runtime, monkeypatch):
    print("Testing an input that does not fit and cannot be divided...")
    result, model, _logs = _run(runtime, monkeypatch, "7" * 200000, [FEE])
    assert result["status"] == "failed"
    [failed] = [step for step in result["steps"] if step["step_id"] == "answer"]
    assert failed["failure"]["code"] == "result_input_too_large"
    # Nothing was cut to fit: no answer was written.
    assert model.payloads("orchestration_compose") == []
    print("Test passed!")


def test_a_writing_that_reaches_its_ceiling_of_gathering_calls_is_not_started_again(runtime, monkeypatch):
    print("Testing a writing that needs more gathering calls than it may make...")
    gather = runtime.composition.gather_statements
    monkeypatch.setattr(
        runtime.composition, "gather_statements",
        lambda pieces, call, **options: gather(pieces, call, **{**options, "max_calls": 1}),
    )
    result, model, logs = _run(runtime, monkeypatch, _record(), [FEE])
    assert result["status"] == "failed"
    [failed] = [step for step in result["steps"] if step["step_id"] == "answer"]
    assert failed["failure"]["code"] == "result_invalid"
    # The same inputs need as many calls again: the server does not start that attempt itself.
    assert failed["failure"]["repeats_on_retry"] is True
    assert len(model.payloads("compose_gather")) == 1 and model.payloads("orchestration_compose") == []
    [logged] = [extra for message, extra in logs if message.endswith("Content preparation could not complete.")]
    assert logged["execution_code"] == "result_gather_call_limit"
    assert logged["validation_rule"] == "gather_call_limit" and logged["gather_call_count"] == 1
    print("Test passed!")


def test_an_answer_an_input_contradicts_is_delivered_with_the_difference_and_logs_its_findings_by_kind(
    runtime, monkeypatch,
):
    print("Testing the record of an answer delivered with a difference...")
    result, model, logs = _run(runtime, monkeypatch, FEE, [WRONG_FEE, WRONG_FEE], items=STAGED_ITEMS[:1])
    # A contradiction is not a failure (decided 2026-12-07, from 1.0.83): after the correction
    # round the answer is delivered, and the reply states the difference after it. Before, the
    # step failed and the turn started another attempt that checked the same answer again.
    assert result["status"] == "completed", result
    assert result["message"].startswith(WRONG_FEE)
    # The answer step was given the input's own words, and wrote the same answer again.
    assert model.payloads("orchestration_compose")[1]["findings"] == [{
        "kind": "contradicted", "sentence": WRONG_FEE, "source_wording": FEE, "pieces": ["facts"],
    }]
    assert len(model.payloads("orchestration_compose")) == 2
    assert not [message for message, _extra in logs if message.endswith("Answer check did not pass.")]
    [delivered] = [extra for message, extra in logs if message == DELIVERED]
    assert delivered["check_status"] == "incomplete" and delivered["reason_code"] == "completeness_no_progress"
    assert delivered["difference_count"] == 1 and delivered["unmet_requirement_count"] == 1
    [measured] = [extra for message, extra in logs if message == MEASURED]
    assert measured["checked_by_claims"] is True
    # The finding counts once: the item the claim addresses is not also missing.
    assert measured["contradicted_finding_count"] == 1 and measured["missing_finding_count"] == 0
    assert measured["requirement_conflicting_count"] == 1
    # The answer written again changed nothing: the corrections ended there.
    assert measured["reason_code"] == "completeness_no_progress" and measured["answer_correction_count"] == 1
    assert measured["answer_write_count"] == 2 and measured["correction_call_count"] == 0
    fields = _measured_fields(measured)
    assert _sent_as_values(MEASURED, fields) == fields
    print("Test passed!")


def test_an_answer_with_a_claim_no_input_supports_is_delivered_with_the_caveat(runtime, monkeypatch):
    print("Testing an answer whose claim no input supports...")
    result, _model, logs = _run(runtime, monkeypatch, RENEWS, [WRONG_FEE, WRONG_FEE], items=STAGED_ITEMS[:1])
    # An answer is delivered with what its check left unmet stated after it (from 1.0.51; a
    # claim an input contradicts is delivered too from 1.0.83).
    assert result["status"] == "completed", result
    assert result["message"].startswith(WRONG_FEE)
    [delivered] = [extra for message, extra in logs if message == DELIVERED]
    assert delivered["check_status"] == "incomplete" and delivered["reason_code"] == "completeness_no_progress"
    assert delivered["unmet_requirement_count"] == 1
    assert not [message for message, _extra in logs if message.endswith("Answer check did not pass.")]
    print("Test passed!")


class _Reader:
    """A retained calculation output, as the tabular requirement reads it."""

    def __init__(self, output_name, *, step_id="calculate", attempt_index=2):
        self.reference = SimpleNamespace(output_name=output_name, producer=SimpleNamespace(
            capability_id="tabular_analyze", step_id=step_id, attempt_index=attempt_index,
        ))
        self.result_kind = "records-v1"
        self.completeness = SimpleNamespace(status="complete")

    def lineage_sources(self):
        return [{"document_id": "document-1"}]


def test_a_calculation_a_compose_step_cannot_answer_from_is_logged_by_input_step_and_attempt(runtime):
    print("Testing the record of an incomplete calculation...")
    step = {"arguments": {"tabular_requirement": {"document_ids": ["document-1"], "mode": "calculation"}}}
    message = "[ORCHESTRATION_EXECUTOR] Content preparation could not complete."
    with pytest.raises(runtime.contracts.ResultContractError) as stopped:
        runtime.result_runtime.validate_tabular_requirement_readers(step, {"rows": _Reader("records")}, None)
    assert stopped.value.code == "result_tabular_calculation_incomplete"
    fields = runtime.composition._contract_error_fields(stopped.value)
    assert fields == {
        "validation_rule": "calculation_outputs_missing",
        "producer_step_id_hash": hashlib.sha256(b"calculate").hexdigest(),
        "calculation_attempt_index": 2, "outputs_not_produced": "coverage,lineage",
    }
    assert _sent_as_values(message, fields) == fields
    # Two calculations that could each answer: which input, and how many.
    readers = {"first": _Reader("records"), "second": _Reader("records", step_id="again")}
    with pytest.raises(runtime.contracts.ResultContractError) as stopped:
        runtime.result_runtime.validate_tabular_requirement_readers(step, readers, None)
    fields = runtime.composition._contract_error_fields(stopped.value)
    assert fields["validation_rule"] == "calculation_not_single"
    assert fields["calculation_input"] == "records" and fields["calculation_input_count"] == 2
    assert _sent_as_values(message, fields) == fields
    print("Test passed!")


def test_a_partial_document_analysis_logs_what_it_refused_and_what_it_read():
    print("Testing the record of a partial document analysis...")
    analysis = import_app_module("functions_document_analysis")
    final_result = {
        "analysis_validation": {
            "status": "partial", "finalized_record_count": 1, "unresolved_candidate_count": 3,
            "coverage": {"assigned_sources": 3, "completed_sources": 2},
            "issues": [{"code": "conflicting_values", "record_id": "r2"}],
        },
        "analysis_diagnostics": {"candidates": [
            {"record_id": "r1", "resolution": "unresolved", "issues": [{"code": "value_out_of_range"}],
             "resolution_issues": [{"code": "unmatched_evidence"}]},
            {"record_id": "r2", "resolution": "unresolved", "issues": []},
            {"record_id": "r3", "resolution": "unresolved", "issues": [{"code": "unresolved_finding"}]},
            {"record_id": "r4", "resolution": "finalized", "issues": [{"code": "value_out_of_range"}]},
        ]},
        "authoritative_result": {"value": []},
    }
    extra = analysis._log_analysis_validation_summary(final_result, {}, {})
    fields = {key: extra[key] for key in extra if key.startswith(("refused_", "source_", "read_source_"))}
    # A finding left out as a stated gap or for its evidence is not refused; an unresolved one
    # whose values the sources disagree on is.
    assert fields == {
        "source_count": 3, "read_source_count": 2, "refused_finding_count": 2,
        "refused_rule_conflicting_values_count": 1, "refused_rule_value_out_of_range_count": 1,
    }
    assert _sent_as_values("[DOCUMENT_ANALYSIS] Final findings validated", fields) == fields
    print("Test passed!")


def test_an_image_token_is_read_where_its_author_wrote_it(runtime):
    print("Testing what the check reads of an image...")
    composition = runtime.composition
    assert "the token its author wrote" in composition.IMAGE_REPRESENTATION
    # The text the check reads keeps each image token where it was written, as a chart token is
    # kept; the images are placed in the answer that is delivered. From 1.0.201 there is no other
    # check, which read them placed.
    source = _source("functions_orchestration_composition.py")
    assert "for specification in outputs if images_placed and (images or missing_images) else ():" in source
    assert "prepared_values(candidate, placed=False, images_placed=False)" in source
    assert not hasattr(composition, "IMAGE_PLACED_REPRESENTATION")
    # Each token is a part of its own, labeled as placed.
    units, _marked = claims.number_answer(f"{FEE}\n[[image:asset_1]]\n![A page](asset:page_1.png)\n")
    assert [(unit["text"], unit.get("placed")) for unit in units] == [
        (FEE, None), ("[[image:asset_1]]", "image"), ("![A page](asset:page_1.png)", "image"),
    ]
    print("Test passed!")


def test_the_claim_check_is_the_only_answer_check(runtime):
    print("Testing that every answer check is the claim check...")
    # From 1.0.201 the setting that chose between two checks is retired, and a saved value of
    # it changes nothing.
    assert "enable_chat_orchestration_claim_check" not in _source("admin_settings_fields.py")
    assert "enable_chat_orchestration_claim_check" not in _source(
        "templates", "admin", "_panes", "chat-orchestration.html",
    )
    for saved in ({}, {"enable_chat_orchestration_claim_check": False}):
        policy = completeness.completeness_policy(saved, "chat_orchestration")
        assert policy[completeness.CLAIM_CHECK_POLICY_KEY] is True
    assert not hasattr(runtime.composition, "_saved_check_policy")
    print("Test passed!")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
