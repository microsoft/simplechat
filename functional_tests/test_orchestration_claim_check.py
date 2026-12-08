#!/usr/bin/env python3
# test_orchestration_claim_check.py
"""
Functional test for the check of an answer claim by claim.
Version: 1.0.122
Implemented in: 1.0.4; corrections from findings and the setting on by default in 1.0.8;
server-numbered parts, items from the person's request, findings counted once, support by
knowledge basis, every finding back to the answer step and emptied structures in 1.0.51;
a contradicted claim delivered with the difference stated, and a first-column cell's row, in
1.0.83
Checker stand-in returns an aspect from: 1.0.6

This test ensures that the server divides an answer into numbered parts by the grammar of
Markdown, that the requested items are listed from the person's request and the plan's
deliverables and never from the step's instruction, that each part is labeled, that the
evidence is asked about each claim in as many calls as it needs, that whether a claim needs a
supporting piece follows the step's knowledge basis, that a claim that does not hold is one
finding and never also a missing item, that every finding goes back to the answer step, that a
correction which empties a structure of the answer goes back once and is then set aside, that a
check entered again repeats no call that finished, and that the check is used only while its
setting is on, which it is by default.
"""
import importlib
import json
import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

claims = importlib.import_module("functions_claim_check")
completeness = importlib.import_module("functions_task_completeness")

ANSWER = (
    "The contract was signed on 3 March. The supplier is Northwind. "
    "The files do not state a renewal date. So the contract is in force."
)
SIGNED = "The contract was signed on 3 March."
SUPPLIER = "The supplier is Northwind."
NO_RENEWAL = "The files do not state a renewal date."
IN_FORCE = "So the contract is in force."
UNKNOWN_SUPPLIER = "The files do not name the supplier."
CORRECTED = ANSWER.replace(SUPPLIER, UNKNOWN_SUPPLIER)
REQUEST = "When was the contract signed? Who is the supplier? When does it renew?"
EVIDENCE = {"contract_file": "Signed 3 March by Northwind.", "memo": "Nothing about renewal."}
# The planner's instruction travels with the person's request; the check reads only the request.
INSTRUCTION = {
    "instruction": "Create a self-contained Markdown answer about the contract.",
    "approved_request": REQUEST,
}
CONTRACT = {"knowledge_basis": "sources", "response_policy": "available_information"}
ITEMS = [
    {"what": "When the contract was signed", "request_parts": ["r1"]},
    {"what": "Who the supplier is", "request_parts": ["r2"]},
    {"what": "When it renews", "request_parts": ["r3"]},
]
LABELS = {
    "u1": ("source", ["i1"], []), "u2": ("source", ["i2"], []),
    "u3": ("absence", ["i3"], []), "u4": ("conclusion", [], ["u1"]),
}
CORRECTED_LABELS = {**LABELS, "u2": ("absence", ["i2"], [])}
CLAIM_POLICY = completeness.completeness_policy(
    {"enable_chat_orchestration_claim_check": True}, "chat_orchestration",
)


def _source(*parts):
    """The text of a file of the application, read and closed."""
    with open(os.path.join(str(APP_ROOT), *parts), encoding="utf-8") as handle:
        return handle.read()


class Model:
    """A model that answers each kind of call from what the test gives it.

    ``labels`` maps a part's id to its ``(role, addresses, rests_on)``, or is a callable given
    the marked answer that returns that map.
    """

    def __init__(self, labels=None, items=None, verdicts=None, follows=True, too_large_above=None):
        self.items = ITEMS if items is None else items
        self.labels = LABELS if labels is None else labels
        # {part id: {piece name: verdict}}; anything not named is silent.
        self.verdicts = {
            "u1": {"contract_file": "supports"}, "u2": {"contract_file": "supports"},
        } if verdicts is None else verdicts
        self.follows = follows
        self.too_large_above = too_large_above
        self.calls = []
        self.payloads = []

    def labels_for(self, marked):
        return self.labels(marked) if callable(self.labels) else self.labels

    def __call__(self, messages, stage, *, response_format=None):
        payload = json.loads(messages[-1]["content"])
        self.calls.append((stage, sorted(payload.get("evidence", {}))))
        self.payloads.append((stage, payload))
        if stage == "completeness_claim_items":
            return json.dumps({"items": self.items})
        if stage == "completeness_claim_labels":
            labels = self.labels_for(payload["answer"])
            return json.dumps({"labels": {
                unit_id: {"role": labels[unit_id][0], "addresses": labels[unit_id][1], "rests_on": labels[unit_id][2]}
                for unit_id in payload["label"]
            }, "person_only": []})
        if stage == "completeness_claim_evidence":
            pieces = list(payload["evidence"])
            if self.too_large_above is not None and len(pieces) > self.too_large_above:
                error = RuntimeError("The request does not fit the model's input budget.")
                error.audit = {"decision": "refused"}
                raise error
            answer = {}
            for claim in payload["claims"]:
                said = self.verdicts.get(claim["id"], {})
                hit = next((piece for piece in pieces if piece in said), None)
                answer[claim["id"]] = {
                    "verdict": said[hit] if hit else "silent", "piece": hit or "",
                    "wording": "The source says otherwise." if hit and said[hit] == "contradicts" else "",
                }
            return json.dumps({"verdicts": answer})
        if stage == "completeness_claim_conclusions":
            return json.dumps({"conclusions": {
                item["id"]: {"follows": self.follows, "reason": "" if self.follows else "It does not follow."}
                for item in payload["conclusions"]
            }})
        raise AssertionError(f"Unexpected stage {stage}")


def _corrected_labels(marked):
    return CORRECTED_LABELS if UNKNOWN_SUPPLIER in marked else LABELS


def _assess(model, *, instruction=INSTRUCTION, contract=CONTRACT, evidence=EVIDENCE, answer=ANSWER,
            stated_gaps=False, **options):
    requirements, record = claims.assess_claims(
        answer, instruction=instruction, contract=contract, evidence=evidence, invoke=model,
        obligations=completeness.NARRATIVE_OBLIGATIONS, stated_gaps=stated_gaps, **options,
    )
    return {item["id"]: item for item in requirements}, record


def _check(model, answer=ANSWER, **options):
    return completeness.check_and_correct(
        answer, instruction=INSTRUCTION, contract=CONTRACT, evidence=EVIDENCE, policy=CLAIM_POLICY,
        invoke=model, validate=options.pop("validate", lambda candidate: []), **options,
    )


def test_the_server_numbers_the_parts_of_the_answer():
    print("Testing that the server divides an answer into numbered parts...")
    answer = (
        "# Recalls\n\n"
        "The data holds 12 recalls. Most are Class II.\n\n"
        "```mermaid\ngraph TD; A-->B\n```\n\n"
        "[[chart:abc123]]\n\n"
        "| Firm | Count |\n| --- | ---: |\n| Acme Foods | 5 (Source: recalls.csv, Page: 1) [#doc_1] |\n\n"
        "- The file covers 2025 only. (Source: recalls.csv, Page: 1) [#doc_1]\n"
        "- (Source: recalls.csv, Page: 2) [#doc_2]\n"
    )
    # The citation markers the server wrote into the answer's inputs, exactly as written (from
    # 1.0.122): they are taken out of the parts, found where the answer copied them, never by a
    # pattern over its text.
    markers = ("(Source: recalls.csv, Page: 1) [#doc_1]", "(Source: recalls.csv, Page: 2) [#doc_2]")
    units, marked = claims.number_answer(answer, markers=markers)
    # Nothing is copied: every part is the answer's own text, found by the grammar of Markdown.
    assert [(unit["id"], unit["text"], unit.get("where"), unit["block"]) for unit in units] == [
        ("u1", "Recalls", None, 1),
        ("u2", "The data holds 12 recalls.", None, 2),
        ("u3", "Most are Class II.", None, 2),
        ("u4", "graph TD; A-->B", {"fenced": "mermaid"}, 3),
        ("u5", "[[chart:abc123]]", {"placed": "chart"}, 4),
        ("u6", "Firm", {"table_header": True}, 5),
        ("u7", "Count", {"table_header": True}, 6),
        # A cell of the first column is named by its row's number (from 1.0.83).
        ("u8", "Acme Foods", {"column": "Firm", "row_number": 1}, 7),
        ("u9", "5", {"column": "Count", "row": "Acme Foods"}, 8),
        # A citation marker states nothing, and a list item of nothing else is no part.
        ("u10", "The file covers 2025 only.", None, 9),
    ]
    assert units[4]["placed"] == "chart" and all("placed" not in unit for unit in units if unit["id"] != "u5")
    assert "# ⟦u1⟧Recalls" in marked
    assert "⟦u2⟧The data holds 12 recalls. ⟦u3⟧Most are Class II." in marked
    assert "| ⟦u6⟧Firm | ⟦u7⟧Count |" in marked and "⟦u5⟧[[chart:abc123]]" in marked
    assert "| ⟦u8⟧Acme Foods | ⟦u9⟧5 |" in marked and "[#doc_" not in marked
    assert marked.replace("⟦", "").count("⟧") == 10
    # Text that only looks like a marker is the answer's own: without the server's markers it is
    # a part like any other.
    plain, _marked = claims.number_answer("Most are Class II. (Source: recalls.csv, Page: 1) [#doc_1]")
    assert [unit["text"] for unit in plain] == ["Most are Class II.", "(Source: recalls.csv, Page: 1) [#doc_1]"]
    # Text the server wrote into the answer holds no part.
    owned = "## Native file evidence\n\n| Location | Field |\n| --- | --- |\n| a.docx | title |"
    units, _marked = claims.number_answer(f"The title is set.\n\n{owned}", server_owned=(owned,))
    assert [unit["text"] for unit in units] == ["The title is set."]
    # A JSON answer is divided at its values, each with its path.
    record = json.dumps({"records": [{"firm": "Acme", "rank": 1, "note": "Five recalls."}]})
    units, marked = claims.number_answer(record, json_text=True)
    assert [(unit["text"], unit["where"]) for unit in units] == [
        ("Acme", {"path": "records[0].firm"}), ("1", {"path": "records[0].rank"}),
        ("Five recalls.", {"path": "records[0].note"}),
    ]
    assert marked.splitlines() == [
        "records[0].firm: ⟦u1⟧Acme", "records[0].rank: ⟦u2⟧1", "records[0].note: ⟦u3⟧Five recalls.",
    ]
    # The person's request is divided the same way.
    request_units, marked_request = claims.number_answer(REQUEST, prefix="r")
    assert [unit["id"] for unit in request_units] == ["r1", "r2", "r3"]
    assert marked_request == "⟦r1⟧When was the contract signed? ⟦r2⟧Who is the supplier? ⟦r3⟧When does it renew?"
    print("Test passed!")


def test_an_answer_whose_claims_all_hold_passes_in_four_small_calls():
    print("Testing an answer every claim of which holds...")
    model = Model()
    requirements, record = _assess(model)
    assert [item["status"] for item in requirements.values()] == ["satisfied"] * 3
    assert list(requirements) == ["requested_content", "supported_claims", "information_limits"]
    # The items call reads the request, the labels call the numbered answer, one call asks all
    # the evidence and one judges the conclusion. No call copies the answer.
    assert model.calls == [
        ("completeness_claim_items", []), ("completeness_claim_labels", []),
        ("completeness_claim_evidence", ["contract_file", "memo"]), ("completeness_claim_conclusions", []),
    ]
    _stage, items_payload = model.payloads[0]
    assert items_payload == {
        "request": "⟦r1⟧When was the contract signed? ⟦r2⟧Who is the supplier? ⟦r3⟧When does it renew?",
        "this_step_delivers": [],
    }
    # The planner's instruction to the step reaches no call.
    assert "self-contained" not in json.dumps(model.payloads)
    _stage, labels_payload = model.payloads[1]
    assert labels_payload["answer"] == (
        "⟦u1⟧The contract was signed on 3 March. ⟦u2⟧The supplier is Northwind. "
        "⟦u3⟧The files do not state a renewal date. ⟦u4⟧So the contract is in force."
    )
    assert labels_payload["label"] == ["u1", "u2", "u3", "u4"]
    assert labels_payload["items"] == [
        {"id": "i1", "what": "When the contract was signed"}, {"id": "i2", "what": "Who the supplier is"},
        {"id": "i3", "what": "When it renews"},
    ]
    _stage, evidence_payload = model.payloads[2]
    assert evidence_payload["answer"] == labels_payload["answer"]
    assert [claim["id"] for claim in evidence_payload["claims"]] == ["u1", "u2", "u3", "u4"]
    # What an item shows a person is the person's own words.
    assert [item["shown"] for item in record["items"]] == [
        "When was the contract signed?", "Who is the supplier?", "When does it renew?",
    ]
    assert record["findings"] == []
    counts = record["counts"]
    assert counts["unit_count"] == 4 and counts["claim_count"] == 4 and counts["label_call_count"] == 1
    assert counts["evidence_call_count"] == 1 and counts["call_count"] == 4 and counts["absence_claim_count"] == 1
    assert requirements["supported_claims"]["evidence_refs"] == ["contract_file"]
    assert requirements["requested_content"]["answer_quote"] in ANSWER
    assert all("shown" not in item for item in requirements.values())
    print("Test passed!")


def test_each_kind_of_claim_is_decided_by_its_own_rule():
    print("Testing the rules that decide whether a claim holds...")
    # A claim no piece supports is one finding, in its own words. The item it addresses is
    # addressed, so it is not also missing (from 1.0.51).
    requirements, record = _assess(Model(verdicts={"u1": {"contract_file": "supports"}}))
    assert requirements["supported_claims"]["status"] == "unsupported"
    assert SUPPLIER in requirements["supported_claims"]["reason"]
    assert requirements["supported_claims"]["shown"] == f'{claims.SHOWN_UNSUPPORTED}: "{SUPPLIER}".'
    assert record["findings"] == [{"kind": "unsupported", "part": "u2", "sentence": SUPPLIER, "claim_kind": "source"}]
    assert requirements["requested_content"]["status"] == "satisfied"

    # A claim a source contradicts is a finding with the source's words, whatever supports it,
    # and the conclusion that rests on it does not hold either.
    requirements, record = _assess(Model(verdicts={
        "u1": {"contract_file": "supports", "memo": "contradicts"}, "u2": {"contract_file": "supports"},
    }, too_large_above=1))
    assert requirements["supported_claims"]["status"] == "conflicting"
    assert requirements["supported_claims"]["evidence_refs"] == ["memo"]
    # The difference is stated on its own line, in the answer's words and the source's, and what
    # could not be confirmed beside it is still shown: before 1.0.83 a difference hid it.
    assert requirements["supported_claims"]["differences"] == [
        f'The answer says "{SIGNED}"; a source says "The source says otherwise.".',
    ]
    assert requirements["supported_claims"]["shown"] == f'{claims.SHOWN_UNSUPPORTED}: "{IN_FORCE}".'
    assert [finding for finding in record["findings"] if finding["kind"] == "contradicted"] == [{
        "kind": "contradicted", "part": "u1", "sentence": SIGNED, "claim_kind": "source",
        "pieces": ["memo"], "source_wording": "The source says otherwise.",
    }]
    assert {
        "kind": "unsupported", "part": "u4", "sentence": IN_FORCE, "claim_kind": "conclusion", "rests_on": [SIGNED],
    } in record["findings"]

    # "The sources do not contain it" holds when no call finds it, and not when one does.
    requirements, record = _assess(Model(verdicts={
        "u1": {"contract_file": "supports"}, "u2": {"contract_file": "supports"}, "u3": {"memo": "contradicts"},
    }))
    assert requirements["supported_claims"]["status"] == "conflicting"
    assert [finding["sentence"] for finding in record["findings"] if finding["kind"] == "contradicted"] == [NO_RENEWAL]

    # A conclusion that does not follow from claims that hold is a finding of its own kind.
    requirements, record = _assess(Model(follows=False))
    assert requirements["supported_claims"]["status"] == "unsupported"
    assert record["findings"] == [{
        "kind": "does_not_follow", "part": "u4", "sentence": IN_FORCE, "claim_kind": "conclusion",
        "why": "It does not follow.", "rests_on": [SIGNED],
    }]
    assert record["counts"]["does_not_follow_finding_count"] == 1

    # Which claims need a supporting piece follows the step's knowledge basis (from 1.0.51).
    general_answer = f"{ANSWER} Northwind makes paper."
    general = {**LABELS, "u5": ("general", [], [])}
    requirements, _record = _assess(Model(labels=general), answer=general_answer)
    assert requirements["supported_claims"]["status"] == "unsupported"
    requirements, _record = _assess(
        Model(labels=general), answer=general_answer,
        contract={**CONTRACT, "knowledge_basis": "sources_and_general_knowledge"},
    )
    assert requirements["supported_claims"]["status"] == "satisfied"
    # A general-knowledge answer states what it knows and what it was given: only what it says
    # the person or the conversation said needs a piece.
    basis_general = {**CONTRACT, "knowledge_basis": "general_knowledge"}
    requirements, record = _assess(Model(verdicts={}), contract=basis_general)
    assert requirements["supported_claims"]["status"] == "satisfied" and record["findings"] == []
    requirements, record = _assess(
        Model(labels={**LABELS, "u2": ("context", ["i2"], [])}, verdicts={}), contract=basis_general,
    )
    assert [finding["sentence"] for finding in record["findings"]] == [SUPPLIER]

    # A requested item no part of the answer addresses is missing, shown in the person's words.
    worth = {**INSTRUCTION, "approved_request": f"{REQUEST} What is it worth?"}
    items = [*ITEMS, {"what": "The contract value", "request_parts": ["r4"]}]
    requirements, record = _assess(Model(items=items), instruction=worth)
    assert requirements["requested_content"]["status"] == "missing"
    assert requirements["requested_content"]["shown"] == f'{claims.SHOWN_MISSING}: "What is it worth?".'
    assert record["findings"] == [{
        "kind": "missing", "item": "i4", "requested_item": "The contract value", "asked": "What is it worth?",
    }]

    # A chart the server places addresses what it shows.
    charted = {**INSTRUCTION, "approved_request": f"{REQUEST} Chart the renewals."}
    items = [*ITEMS, {"what": "A chart of renewals", "request_parts": ["r4"]}]
    requirements, record = _assess(
        Model(items=items, labels={**LABELS, "u5": ("placed", ["i4"], [])}),
        answer=f"{ANSWER}\n\n[[chart:renewals]]", instruction=charted,
    )
    assert requirements["requested_content"]["status"] == "satisfied"
    assert record["counts"]["placed_count"] == 1 and record["findings"] == []
    print("Test passed!")


def test_items_come_from_the_request_and_the_plan_never_the_instruction():
    print("Testing where the requested items come from...")
    instruction = {
        **INSTRUCTION,
        "this_step_delivers": [{
            "id": "renewal_chart", "relation": "delivers", "kind": "chart", "requested": "explicit",
            "description": "A chart of renewals by month",
        }],
        "other_steps_deliver": [{"kind": "file", "description": "A CSV of the contracts"}],
        "not_available": ["A slide deck of the contracts"],
    }
    items = [
        *({**item, "deliverables": []} for item in ITEMS),
        {"what": "A renewals chart", "request_parts": [], "deliverables": ["renewal_chart"]},
        # Neither a part of the request nor a deliverable: not an item of this request.
        {"what": "A self-contained Markdown answer", "request_parts": ["r9"], "deliverables": []},
    ]
    model = Model(items=items, labels={**LABELS, "u4": ("conclusion", ["i4"], ["u1"])})
    _requirements, record = _assess(model, instruction=instruction)
    _stage, payload = model.payloads[0]
    assert set(payload) == {"request", "this_step_delivers", "other_steps_deliver", "not_available"}
    assert payload["this_step_delivers"] == instruction["this_step_delivers"]
    assert payload["other_steps_deliver"] == instruction["other_steps_deliver"]
    assert payload["not_available"] == ["A slide deck of the contracts"]
    assert [item["id"] for item in record["items"]] == ["i1", "i2", "i3", "i4"]
    # An item from a deliverable shows the plan's description of it.
    assert record["items"][3]["shown"] == "A chart of renewals by month"
    assert record["counts"]["item_unreferenced_count"] == 1
    schema = claims.items_response_format(["renewal_chart"])["json_schema"]["schema"]
    assert schema["properties"]["items"]["items"]["properties"]["deliverables"]["items"]["enum"] == ["renewal_chart"]
    print("Test passed!")


def test_the_evidence_is_asked_in_as_many_calls_as_it_needs():
    print("Testing that evidence which does not fit one call is asked in parts...")
    evidence = {f"piece_{index}": f"Text {index}." for index in range(5)}
    model = Model(verdicts={"u1": {"piece_3": "supports"}, "u2": {"piece_0": "supports"}}, too_large_above=2)
    requirements, record = _assess(model, evidence=evidence)
    asked = [pieces for stage, pieces in model.calls if stage == "completeness_claim_evidence"]
    # Calls that did not fit were divided; every piece was asked exactly once in a call that fit.
    fitted = [pieces for pieces in asked if len(pieces) <= 2]
    assert sorted(piece for pieces in fitted for piece in pieces) == sorted(evidence)
    assert record["counts"]["evidence_call_count"] == len(fitted) == 3
    # Support needs one call; absence needs every call.
    assert [item["status"] for item in requirements.values()] == ["satisfied"] * 3
    # One piece that does not fit a call cannot be divided: the check cannot be made.
    with pytest.raises(RuntimeError):
        _assess(Model(too_large_above=0), evidence={"only": "Text."})
    # A check that would need more calls than it may make is not a pass.
    many = {f"piece_{index}": "Text." for index in range(claims.MAX_EVIDENCE_CALLS + 2)}
    with pytest.raises(claims.ClaimCheckError) as limit:
        _assess(Model(too_large_above=1), evidence=many)
    assert limit.value.code == "completeness_context_limit"
    print("Test passed!")


def test_a_check_entered_again_repeats_no_call_that_finished():
    print("Testing that a check resumes from what it saved...")
    saved = []
    first = Model()
    _assess(first, save=saved.append)
    # Saved after the items, the labels, the claims, the evidence, the conclusion and the result.
    assert len(saved) == 6
    assert saved[0]["items"] and saved[0]["labels"] == {} and saved[0]["claims"] is None
    # Entered again after the items: they are not asked again.
    again = Model()
    _assess(again, saved=saved[0])
    assert [stage for stage, _pieces in again.calls] == [
        "completeness_claim_labels", "completeness_claim_evidence", "completeness_claim_conclusions",
    ]
    # Entered again with everything answered: no call at all, and the same result.
    done = Model()
    requirements, _record = _assess(done, saved=saved[-1])
    assert done.calls == [] and [item["status"] for item in requirements.values()] == ["satisfied"] * 3
    # What was saved for another answer is not used for this one.
    other = Model(labels={"u1": ("general", ["i1"], [])})
    _assess(other, saved=saved[-1], answer="Another answer.")
    assert other.calls[0][0] == "completeness_claim_items"
    # A record saved by an earlier version of the check is neither resumed nor carried.
    earlier = {**saved[-1], "version": 2}
    assert claims._prior_of(earlier) is None
    print("Test passed!")


def test_an_error_in_any_call_is_an_error_of_the_check_and_never_a_pass():
    print("Testing that a reply the check cannot use ends the check...")

    class Unlabeled(Model):
        def __call__(self, messages, stage, *, response_format=None):
            reply = super().__call__(messages, stage, response_format=response_format)
            if stage == "completeness_claim_labels":
                labels = json.loads(reply)["labels"]
                labels.pop("u2")
                return json.dumps({"labels": labels, "person_only": []})
            return reply

    # Every part of a labels call is labeled, by its id.
    with pytest.raises(claims.ClaimCheckError) as refused:
        _assess(Unlabeled())
    assert refused.value.code == "completeness_report_invalid"
    assert refused.value.details["reply_rule"] == "labels_incomplete"
    # A continuation is the rest of the part just before it, in the same block.
    with pytest.raises(claims.ClaimCheckError) as refused:
        _assess(Model(labels={**LABELS, "u1": ("continuation", [], [])}))
    assert refused.value.details["reply_rule"] == "continuation_invalid"
    with pytest.raises(claims.ClaimCheckError) as refused:
        _assess(
            Model(labels={**LABELS, "u2": ("continuation", [], [])}),
            answer=ANSWER.replace(" The supplier", "\n\nThe supplier"),
        )
    assert refused.value.details["reply_rule"] == "continuation_invalid"
    # Within its block a continuation joins the part before it, as one claim.
    _requirements, record = _assess(Model(labels={**LABELS, "u2": ("continuation", ["i2"], [])}))
    assert record["claims"][0]["text"] == f"{SIGNED} {SUPPLIER}" and record["claims"][0]["units"] == ["u1", "u2"]
    assert record["counts"]["continuation_count"] == 1 and record["counts"]["claim_count"] == 3
    # A chart the server places is labeled placed, and nothing else.
    with pytest.raises(claims.ClaimCheckError) as refused:
        _assess(Model(labels={**LABELS, "u5": ("source", [], [])}), answer=f"{ANSWER}\n\n[[chart:renewals]]")
    assert refused.value.details["reply_rule"] == "label_invalid"
    with pytest.raises(claims.ClaimCheckError) as refused:
        _assess(Model(items="none"))
    assert refused.value.code == "completeness_report_invalid"
    assert refused.value.details["reply_rule"] == "items_required"

    class Partial(Model):
        def __call__(self, messages, stage, *, response_format=None):
            reply = super().__call__(messages, stage, response_format=response_format)
            if stage == "completeness_claim_evidence":
                verdicts = json.loads(reply)["verdicts"]
                verdicts.pop("u2")
                return json.dumps({"verdicts": verdicts})
            return reply

    with pytest.raises(claims.ClaimCheckError) as refused:
        _assess(Partial())
    assert refused.value.code == "completeness_report_invalid"

    class Elsewhere(Model):
        def __call__(self, messages, stage, *, response_format=None):
            reply = super().__call__(messages, stage, response_format=response_format)
            if stage == "completeness_claim_evidence":
                verdicts = json.loads(reply)["verdicts"]
                verdicts["u1"]["piece"] = "a_piece_that_was_not_supplied"
                return json.dumps({"verdicts": verdicts})
            return reply

    with pytest.raises(claims.ClaimCheckError) as refused:
        _assess(Elsewhere())
    assert refused.value.code == "completeness_evidence_invalid"

    # The call made again first is told the rule the last reply broke; no other call is.
    model = Model()
    _assess(model, problem={"code": "completeness_report_invalid", "reply_rule": "labels_incomplete"})
    assert model.payloads[0][1]["problem"] == {
        "rule": "labels_incomplete", "explanation": claims.REPLY_PROBLEMS["labels_incomplete"],
    }
    assert all("problem" not in payload for _stage, payload in model.payloads[1:])
    print("Test passed!")


def test_an_item_only_stated_as_absent_is_reported_for_gathering_again():
    print("Testing what the check says about an item the answer only states as not found...")
    requirements, _record = _assess(Model(), stated_gaps=True)
    assert requirements["requested_content"]["met_by"] == "stated_gap"
    assert "When it renews" in requirements["requested_content"]["reason"]
    assert requirements["supported_claims"]["met_by"] == "answer"
    requirements, _record = _assess(Model(verdicts={"u3": {}}), stated_gaps=True)
    assert requirements["supported_claims"]["met_by"] == "not_met"
    assert "met_by" not in _assess(Model())[0]["requested_content"]
    print("Test passed!")


def test_a_correction_that_empties_a_structure_is_found():
    print("Testing what a correction can leave without content...")
    before = (
        "# Recalls\n\nThe data holds 12 recalls.\n\n"
        "```simplechart\n{\"type\": \"bar\"}\n```\n\n"
        "| Firm | Count |\n| --- | --- |\n| Acme | 5 |\n| Beta | 7 |\n\n"
        "## Notes\n\n- The file covers 2025 only. (Source: recalls.csv, Page: 1) [#doc_1]\n"
    )
    assert not claims.empty_structures(before)
    after = (
        "# Recalls\n\nThe data holds 12 recalls.\n\n"
        "```simplechart\n```\n\n"
        "| Firm | Count |\n| --- | --- |\n| Acme | |\n| Beta | (Source: recalls.csv, Page: 1) [#doc_1] |\n\n"
        "## Notes\n\n- (Source: recalls.csv, Page: 1) [#doc_1]\n"
    )
    # A cell or list item that holds only a citation marker the server wrote holds nothing: the
    # check is given the markers exactly as written (from 1.0.122).
    marker = "(Source: recalls.csv, Page: 1) [#doc_1]"
    found = claims.emptied_structures(before, after, markers=(marker,))
    assert [(item["structure"], item.get("name"), item["count"]) for item in found] == [
        ("fence", "simplechart", 1), ("list_item", None, 1), ("section", "Notes", 1), ("table_column", "Count", 1),
    ]
    assert all(item["kind"] == claims.EMPTIED for item in found)
    assert found[0]["rule"] == f"{claims.EMPTIED_RULES['fence']} {claims.EMPTIED_REMEDY}"
    # A structure removed together with what it held is not emptied.
    assert claims.emptied_structures(before, before.replace("```simplechart\n{\"type\": \"bar\"}\n```\n\n", "")) == []
    # Rows that lost their header and separator row no longer form a table.
    headless = before.replace("| Firm | Count |\n| --- | --- |\n", "")
    assert [(item["structure"], item["count"]) for item in claims.emptied_structures(before, headless)] == [
        ("table_header", 1),
    ]
    # In a JSON answer a value that held content and holds none, by its path.
    record = json.dumps({"records": [{"firm": "Acme", "rank": 1}, {"firm": "Beta", "rank": 2}]})
    blank = json.dumps({"records": [{"firm": "Acme", "rank": None}, {"firm": "Beta", "rank": None}]})
    assert [
        (item["structure"], item["name"], item["count"])
        for item in claims.emptied_structures(record, blank, json_text=True)
    ] == [("value", "records[].rank", 2)]
    print("Test passed!")


def test_every_finding_goes_back_to_the_answer_step():
    print("Testing that the answer step writes the answer again from every finding...")
    given = []

    def answer_again(current, findings):
        given.append((current, findings))
        return CORRECTED

    states = []
    model = Model(labels=_corrected_labels, verdicts={"u1": {"contract_file": "supports"}})
    answer, state = _check(model, checkpoint=states.append, answer_again=answer_again)
    assert answer == CORRECTED and state["status"] == "complete" and state["corrections"] == 1
    # The finding in the answer's own words; the answer step has its inputs (from 1.0.51).
    assert given == [(ANSWER, [{"kind": "unsupported", "sentence": SUPPLIER}])]
    assert state["correction_actors"] == ["answer"]
    # The items are listed once; only the sentence that changed is asked again.
    assert [stage for stage, _pieces in model.calls] == [
        "completeness_claim_items", "completeness_claim_labels", "completeness_claim_evidence",
        "completeness_claim_conclusions", "completeness_claim_labels", "completeness_claim_evidence",
    ]
    assert state["claim_counts"]["carried_claim_count"] == 3 and state["claim_counts"]["asked_claim_count"] == 1
    assert state["claim_findings"] == [] and state["claim_items_version"] == claims.CLAIM_CHECK_VERSION
    assert [item["id"] for item in state["requirements"]] == [
        "requested_content", "supported_claims", "information_limits",
    ]
    # What each call returned was saved as it arrived.
    assert any(isinstance(saved.get("claim_check"), dict) for saved in states)
    measures = completeness.check_measures(state)
    assert measures["answer_correction_count"] == 1 and measures["labels_call_count"] == 2
    assert measures["items_call_count"] == 1 and measures["unsupported_finding_count"] == 0

    # A finding the last correction was given that comes back unchanged ends the corrections.
    reworded = ANSWER.replace("3 March", "3 March 2024")
    _answer, state = _check(
        Model(verdicts={"u1": {"contract_file": "supports"}}), answer_again=lambda current, findings: reworded,
    )
    assert state["status"] == "incomplete" and state["reason_code"] == completeness.CORRECTION_REPEATED
    assert state["candidate"] == reworded and state["repeated_finding_count"] == 1
    print("Test passed!")


def test_no_finding_of_the_claim_check_withholds_an_answer():
    print("Testing which findings withhold an answer...")
    # Without an answer step to act, the findings are reported with the answer.
    answer, state = _check(Model(verdicts={"u1": {"contract_file": "supports"}}))
    assert answer == ANSWER and state["status"] == "incomplete"
    assert state["reason_code"] == "completeness_requirements_unmet"
    # An unsupported claim is delivered, with the caveat naming it (from 1.0.51).
    assert completeness.answer_deliverable_with_gaps(state) is True
    report = {**completeness.public_completeness_report(state), "delivered_with_gaps": True}
    assert completeness.unmet_requirements_note([report]) == (
        f'{completeness.UNMET_NOTE_HEADING}\n- {claims.SHOWN_UNSUPPORTED}: "{SUPPLIER}".'
    )
    # A requested item nothing addresses is delivered, shown in the person's words.
    worth = {**INSTRUCTION, "approved_request": f"{REQUEST} What is it worth?"}
    _answer, state = completeness.check_and_correct(
        ANSWER, instruction=worth, contract=CONTRACT, evidence=EVIDENCE, policy=CLAIM_POLICY,
        invoke=Model(items=[*ITEMS, {"what": "The contract value", "request_parts": ["r4"]}]),
        validate=lambda candidate: [],
    )
    assert completeness.answer_deliverable_with_gaps(state) is True
    report = {**completeness.public_completeness_report(state), "delivered_with_gaps": True}
    assert completeness.unmet_requirements_note([report]).endswith(f'- {claims.SHOWN_MISSING}: "What is it worth?".')
    # A claim a source contradicts is delivered too, with the difference stated as information
    # before what could not be confirmed (decided 2026-12-07, from 1.0.83; before, it withheld it).
    _answer, state = _check(Model(verdicts={"u1": {"memo": "contradicts"}, "u2": {"contract_file": "supports"}}))
    assert state["status"] == "incomplete" and completeness.answer_deliverable_with_gaps(state) is True
    report = {**completeness.public_completeness_report(state), "delivered_with_gaps": True}
    assert completeness.unmet_requirements_note([report]) == (
        f'{completeness.DIFFERENCES_NOTE_HEADING}\n- The answer says "{SIGNED}"; a source says "The source says otherwise.".'
        f'\n\n{completeness.UNMET_NOTE_HEADING}\n- {claims.SHOWN_UNSUPPORTED}: "{IN_FORCE}".'
    )
    # Under the check made on the whole answer an unsupported claim still withholds it.
    whole = {"status": "incomplete", "deterministic_status": "passed", "candidate": ANSWER, "policy": {}, "attempts": [{
        "candidate_sha256": completeness._digest(ANSWER),
        "deficiencies": [{"id": "supported_claims", "status": "unsupported"}],
    }]}
    assert completeness.answer_deliverable_with_gaps(whole) is False
    print("Test passed!")


def test_a_correction_that_empties_goes_back_once_and_is_then_set_aside():
    print("Testing what becomes of a correction that empties a structure...")
    headed = f"## Contract\n\n{ANSWER}"
    headed_labels = {
        "u1": ("heading", [], []), "u2": ("source", ["i1"], []), "u3": ("source", ["i2"], []),
        "u4": ("absence", ["i3"], []), "u5": ("conclusion", [], ["u2"]),
    }
    corrected_labels = {**headed_labels, "u3": ("absence", ["i2"], [])}

    def labels(marked):
        return corrected_labels if UNKNOWN_SUPPLIER in marked else headed_labels

    verdicts = {"u2": {"contract_file": "supports"}}
    calls = []

    def emptying(current, findings):
        calls.append(findings)
        return "## Contract\n"

    answer, state = _check(Model(labels=labels, verdicts=verdicts), answer=headed, answer_again=emptying)
    # Told once what it emptied, it emptied again: the correction is set aside and the answer kept.
    assert answer == headed and state["candidate"] == headed
    assert state["status"] == "incomplete" and state["reason_code"] == completeness.CORRECTION_EMPTIED
    assert state["emptied_returned"] is True and state["emptied_structure_count"] == 1
    assert calls[0] == [{"kind": "unsupported", "sentence": SUPPLIER}]
    assert calls[1] == [{"kind": "unsupported", "sentence": SUPPLIER}, {
        "kind": claims.EMPTIED, "structure": "section", "name": "Contract", "count": 1,
        "rule": f"{claims.EMPTIED_RULES['section']} {claims.EMPTIED_REMEDY}",
    }]
    assert len(calls) == 2
    # The answer it kept is delivered with what its check found.
    assert completeness.answer_deliverable_with_gaps(state) is True
    measures = completeness.check_measures(state)
    assert measures["emptied_structure_count"] == 1 and measures["emptied_returned"] is True
    assert measures["reason_code"] == completeness.CORRECTION_EMPTIED

    # Told what it emptied, it filled it: the corrected answer is checked.
    replies = iter(["## Contract\n", f"## Contract\n\n{CORRECTED}"])
    answer, state = _check(
        Model(labels=labels, verdicts=verdicts), answer=headed, answer_again=lambda current, findings: next(replies),
    )
    assert answer == f"## Contract\n\n{CORRECTED}" and state["status"] == "complete"
    assert state["emptied_returned"] is True and state["corrections"] == 1

    # The correction of a broken format is held to the same rule, given what it emptied.
    seen = []

    def format_model(messages, stage, *, response_format=None, copies=None):
        assert stage == "completeness_correct"
        seen.append(json.loads(messages[-1]["content"]))
        return "## Contract\n"

    answer, state = _check(
        format_model, answer=headed, validate=lambda candidate: ["The declared output format is invalid."],
    )
    assert answer == headed and state["reason_code"] == completeness.CORRECTION_EMPTIED
    assert "emptied" not in seen[0] and seen[1]["emptied"][0]["structure"] == "section"
    assert len(seen) == 2
    print("Test passed!")


def test_a_correction_reply_is_the_object_it_is_asked_for():
    print("Testing the reply a correction of a text answer gives...")
    assert completeness.candidate_from_reply('{"candidate": "The answer."}') == "The answer."
    assert completeness.candidate_from_reply('```json\n{"candidate": "The answer."}\n```') == "The answer."
    for reply in ("The answer.", '{"candidate": ""}', '{"candidate": "x", "notes": "y"}', '{"answer": "x"}', "[]"):
        with pytest.raises(completeness.CompletenessError) as refused:
            completeness.candidate_from_reply(reply)
        assert str(refused.value) == "completeness_correction_invalid"
        assert refused.value.details == {"reply_rule": "candidate_object_required"}
    schema = completeness.CANDIDATE_RESPONSE_FORMAT["json_schema"]
    assert schema["strict"] is True and schema["schema"]["required"] == ["candidate"]
    assert "candidate_object_required" in completeness._DIAGNOSTIC_RULES
    print("Test passed!")


def test_the_claim_check_is_the_answer_check_only_while_its_setting_is_on():
    print("Testing the setting...")
    assert CLAIM_POLICY[completeness.CLAIM_CHECK_POLICY_KEY] is True
    for settings, scope in (
        ({}, "chat_orchestration"), ({"enable_chat_orchestration_claim_check": False}, "chat_orchestration"),
        ({"enable_chat_orchestration_claim_check": "yes"}, "chat_orchestration"),
        ({"enable_chat_orchestration_claim_check": True}, "workflow"),
    ):
        assert completeness.CLAIM_CHECK_POLICY_KEY not in completeness.completeness_policy(settings, scope)
    # With the setting off the same answer is checked in one call, as before.
    off = completeness.completeness_policy({}, "chat_orchestration")
    seen = []

    def single(messages, stage, *, response_format=None):
        seen.append(stage)
        return json.dumps({"requirements": {
            # Each judgment says what it is about (from 1.0.6).
            identifier: {
                "status": "satisfied", "reason": "ok", "evidence_refs": [], "answer_quote": SIGNED,
                "aspect": "content",
            }
            for identifier, _text in completeness.NARRATIVE_OBLIGATIONS
        }})

    completeness.check_and_correct(
        ANSWER, instruction=INSTRUCTION, contract=CONTRACT, evidence=EVIDENCE, policy=off, invoke=single,
        validate=lambda candidate: [],
    )
    assert seen == ["completeness_check"]

    settings_source = _source("functions_settings.py")
    fields_source = _source("admin_settings_fields.py")
    pane_source = _source("templates", "admin", "_panes", "chat-orchestration.html")
    saved_source = _source("route_frontend_admin_settings.py")
    # On by default from 1.0.8; a deployment that saved it off keeps it off.
    assert "'enable_chat_orchestration_claim_check': True," in settings_source
    assert '"key": "enable_chat_orchestration_claim_check"' in fields_source
    assert 'name="enable_chat_orchestration_claim_check"' in pane_source
    assert "form_data.get('enable_chat_orchestration_claim_check') == 'on'" in saved_source
    print("Test passed!")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
