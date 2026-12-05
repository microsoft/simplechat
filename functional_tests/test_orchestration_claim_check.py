#!/usr/bin/env python3
# test_orchestration_claim_check.py
"""
Functional test for the check of an answer claim by claim.
Version: 1.0.8
Implemented in: 1.0.4; corrections from findings and the setting on by default in 1.0.8
Checker stand-in returns an aspect from: 1.0.6

This test ensures that the check lists the claims of an answer without evidence, asks the
evidence about each claim in as many calls as the evidence needs, decides by fixed rules
whether each claim holds, returns the sentences that did not pass as findings, never
repeats a call that finished, and is used only while its setting is on, which it is by default.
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
EVIDENCE = {"contract_file": "Signed 3 March by Northwind.", "memo": "Nothing about renewal."}
INSTRUCTION = {"instruction": "Say when the contract was signed, who the supplier is and when it renews."}
CONTRACT = {"knowledge_basis": "sources", "response_policy": "available_information"}


def _source(*parts):
    """The text of a file of the application, read and closed."""
    with open(os.path.join(str(APP_ROOT), *parts), encoding="utf-8") as handle:
        return handle.read()


def _listing(*extra, items=None):
    return {
        "items": items or [
            {"id": "a", "text": "When the contract was signed"}, {"id": "b", "text": "Who the supplier is"},
            {"id": "c", "text": "When it renews"},
        ],
        "claims": [
            {"id": "1", "text": SIGNED, "kind": "source", "addresses": ["a"], "rests_on": []},
            {"id": "2", "text": SUPPLIER, "kind": "source", "addresses": ["b"], "rests_on": []},
            {"id": "3", "text": NO_RENEWAL, "kind": "absence", "addresses": ["c"], "rests_on": []},
            {"id": "4", "text": IN_FORCE, "kind": "conclusion", "addresses": [], "rests_on": ["1"]},
            *extra,
        ],
    }


class Model:
    """A model that answers each kind of call from what the test gives it."""

    def __init__(self, listing=None, verdicts=None, follows=True, too_large_above=None):
        self.listing = listing or _listing()
        # {server claim id: {piece name: verdict}}; anything not named is silent.
        self.verdicts = verdicts or {
            "claim_1": {"contract_file": "supports"}, "claim_2": {"contract_file": "supports"},
        }
        self.follows = follows
        self.too_large_above = too_large_above
        self.calls = []

    def __call__(self, messages, stage, *, response_format=None):
        payload = json.loads(messages[-1]["content"])
        self.calls.append((stage, sorted(payload.get("evidence", {}))))
        if stage == "completeness_claims":
            return json.dumps(self.listing)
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


def _assess(model, *, contract=CONTRACT, evidence=EVIDENCE, answer=ANSWER, stated_gaps=False, **options):
    requirements, record = claims.assess_claims(
        answer, instruction=INSTRUCTION, contract=contract, evidence=evidence, invoke=model,
        obligations=completeness.NARRATIVE_OBLIGATIONS, stated_gaps=stated_gaps, **options,
    )
    return {item["id"]: item for item in requirements}, record


def test_an_answer_whose_claims_all_hold_passes_in_three_small_calls():
    print("Testing an answer every claim of which holds...")
    model = Model()
    requirements, record = _assess(model)
    assert [item["status"] for item in requirements.values()] == ["satisfied"] * 3
    assert list(requirements) == ["requested_content", "supported_claims", "information_limits"]
    # The listing reads no evidence; one call asks all the evidence; one judges the conclusion.
    assert model.calls == [
        ("completeness_claims", []), ("completeness_claim_evidence", ["contract_file", "memo"]),
        ("completeness_claim_conclusions", []),
    ]
    assert record["findings"] == []
    assert record["counts"]["claim_count"] == 4 and record["counts"]["evidence_call_count"] == 1
    assert record["counts"]["call_count"] == 3 and record["counts"]["absence_claim_count"] == 1
    assert requirements["supported_claims"]["evidence_refs"] == ["contract_file"]
    assert requirements["requested_content"]["answer_quote"] in ANSWER
    print("Test passed!")


def test_each_kind_of_claim_is_decided_by_its_own_rule():
    print("Testing the rules that decide whether a claim holds...")
    # A claim no call supports is a finding, with its sentence.
    requirements, record = _assess(Model(verdicts={"claim_1": {"contract_file": "supports"}}))
    assert requirements["supported_claims"]["status"] == "unsupported"
    assert SUPPLIER in requirements["supported_claims"]["reason"]
    assert {"kind": "unsupported", "sentence": SUPPLIER, "claim_kind": "source"} in record["findings"]
    # The item it addressed is then addressed by no claim that holds.
    assert requirements["requested_content"]["status"] == "missing"
    assert "Who the supplier is" in requirements["requested_content"]["reason"]

    # A claim a source contradicts is a finding with the source's wording, whatever supports it.
    requirements, record = _assess(Model(verdicts={
        "claim_1": {"contract_file": "supports", "memo": "contradicts"}, "claim_2": {"contract_file": "supports"},
    }, too_large_above=1))
    assert requirements["supported_claims"]["status"] == "conflicting"
    assert requirements["supported_claims"]["evidence_refs"] == ["memo"]
    contradicted = [finding for finding in record["findings"] if finding["kind"] == "contradicted"]
    assert contradicted[0]["sentence"] == SIGNED and contradicted[0]["source_wording"] == "The source says otherwise."
    # The conclusion that rests on it does not hold either; its finding names what it rests on.
    assert {
        "kind": "unsupported", "sentence": IN_FORCE, "claim_kind": "conclusion", "rests_on": [SIGNED],
    } in record["findings"]

    # "The sources do not contain it" holds when no call finds it, and not when one does.
    requirements, record = _assess(Model(verdicts={
        "claim_1": {"contract_file": "supports"}, "claim_2": {"contract_file": "supports"},
        "claim_3": {"memo": "contradicts"},
    }))
    assert requirements["supported_claims"]["status"] == "conflicting"
    assert [finding["sentence"] for finding in record["findings"] if finding["kind"] == "contradicted"] == [NO_RENEWAL]

    # A conclusion that does not follow from claims that hold is a finding of its own kind.
    requirements, record = _assess(Model(follows=False))
    assert requirements["supported_claims"]["status"] == "unsupported"
    assert record["findings"] == [{
        "kind": "does_not_follow", "sentence": IN_FORCE, "claim_kind": "conclusion", "why": "It does not follow.",
        "rests_on": [SIGNED],
    }]
    assert record["counts"]["does_not_follow_finding_count"] == 1

    # General knowledge holds only where the contract allows it.
    general = {"id": "5", "text": "Northwind", "kind": "general", "addresses": [], "rests_on": []}
    requirements, record = _assess(Model(listing=_listing(general)))
    assert requirements["supported_claims"]["status"] == "unsupported"
    requirements, record = _assess(
        Model(listing=_listing(general)), contract={**CONTRACT, "knowledge_basis": "sources_and_general_knowledge"},
    )
    assert requirements["supported_claims"]["status"] == "satisfied"

    # A requested item no claim addresses is missing.
    listing = _listing(items=[*_listing()["items"], {"id": "d", "text": "The contract value"}])
    requirements, record = _assess(Model(listing=listing))
    assert requirements["requested_content"]["status"] == "missing"
    assert {"kind": "missing", "requested_item": "The contract value", "item_id": "item_4"} in record["findings"]
    print("Test passed!")


def test_the_evidence_is_asked_in_as_many_calls_as_it_needs():
    print("Testing that evidence which does not fit one call is asked in parts...")
    evidence = {f"piece_{index}": f"Text {index}." for index in range(5)}
    model = Model(verdicts={"claim_1": {"piece_3": "supports"}, "claim_2": {"piece_0": "supports"}}, too_large_above=2)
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
    assert len(saved) == 4 and saved[0]["verdicts"] == {} and saved[0]["listing"] is not None
    # Entered again after the listing: the listing is not asked again.
    again = Model()
    _assess(again, saved=saved[0])
    assert [stage for stage, _pieces in again.calls] == [
        "completeness_claim_evidence", "completeness_claim_conclusions",
    ]
    # Entered again with everything answered: no call at all, and the same result.
    done = Model()
    requirements, record = _assess(done, saved=saved[-1])
    assert done.calls == [] and [item["status"] for item in requirements.values()] == ["satisfied"] * 3
    # What was saved for another answer is not used for this one.
    other = Model(listing={"items": [{"id": "a", "text": "Something"}], "claims": [
        {"id": "1", "text": "Another answer.", "kind": "general", "addresses": ["a"], "rests_on": []},
    ]})
    _assess(other, saved=saved[-1], answer="Another answer.")
    assert other.calls[0][0] == "completeness_claims"
    print("Test passed!")


def test_an_error_in_any_call_is_an_error_of_the_check_and_never_a_pass():
    print("Testing that a reply the check cannot use ends the check...")
    invented = _listing({"id": "9", "text": "A sentence the answer does not hold.", "kind": "source",
                         "addresses": [], "rests_on": []})
    with pytest.raises(claims.ClaimCheckError) as refused:
        _assess(Model(listing=invented))
    assert refused.value.code == "completeness_candidate_reference_invalid"
    assert refused.value.details["candidate_reference_rule"] == "answer_quote_not_in_candidate"
    assert "A sentence" not in json.dumps(refused.value.details)
    with pytest.raises(claims.ClaimCheckError) as refused:
        _assess(Model(listing={"items": "none", "claims": []}))
    assert refused.value.code == "completeness_report_invalid"

    class Partial(Model):
        def __call__(self, messages, stage, *, response_format=None):
            reply = super().__call__(messages, stage, response_format=response_format)
            if stage == "completeness_claim_evidence":
                verdicts = json.loads(reply)["verdicts"]
                verdicts.pop("claim_2")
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
                verdicts["claim_1"]["piece"] = "a_piece_that_was_not_supplied"
                return json.dumps({"verdicts": verdicts})
            return reply

    with pytest.raises(claims.ClaimCheckError) as refused:
        _assess(Elsewhere())
    assert refused.value.code == "completeness_evidence_invalid"
    print("Test passed!")


def test_an_item_only_stated_as_absent_is_reported_for_gathering_again():
    print("Testing what the check says about an item the answer only states as not found...")
    requirements, _record = _assess(Model(), stated_gaps=True)
    assert requirements["requested_content"]["met_by"] == "stated_gap"
    assert "When it renews" in requirements["requested_content"]["reason"]
    assert requirements["supported_claims"]["met_by"] == "answer"
    requirements, _record = _assess(Model(verdicts={"claim_3": {}}), stated_gaps=True)
    assert requirements["supported_claims"]["met_by"] == "not_met"
    assert "met_by" not in _assess(Model())[0]["requested_content"]
    print("Test passed!")


def test_the_claim_check_is_the_answer_check_only_while_its_setting_is_on():
    print("Testing the setting and the check as the answer step runs it...")
    on = completeness.completeness_policy({"enable_chat_orchestration_claim_check": True}, "chat_orchestration")
    assert on[completeness.CLAIM_CHECK_POLICY_KEY] is True
    for settings, scope in (
        ({}, "chat_orchestration"), ({"enable_chat_orchestration_claim_check": False}, "chat_orchestration"),
        ({"enable_chat_orchestration_claim_check": "yes"}, "chat_orchestration"),
        ({"enable_chat_orchestration_claim_check": True}, "workflow"),
    ):
        assert completeness.CLAIM_CHECK_POLICY_KEY not in completeness.completeness_policy(settings, scope)

    # Through the answer check itself: the unsupported sentence goes to an edit, which is given
    # no evidence (from 1.0.8), and only the new sentence of the edited answer is asked again.
    unknown = "The files do not name the supplier."
    corrected = ANSWER.replace(SUPPLIER, unknown)
    states = []

    class Run(Model):
        def __call__(self, messages, stage, *, response_format=None):
            if stage == "completeness_edit":
                self.calls.append((stage, []))
                self.correction = json.loads(messages[-1]["content"])
                return corrected
            payload = json.loads(messages[-1]["content"])
            if stage == "completeness_claims" and payload["candidate"] == corrected:
                self.calls.append((stage, []))
                # The items are given: the request has not changed.
                assert [item["id"] for item in payload["items"]] == ["item_1", "item_2", "item_3"]
                return json.dumps({"claims": [
                    {"id": "1", "text": SIGNED, "kind": "source", "addresses": ["item_1"], "rests_on": []},
                    {"id": "2", "text": unknown, "kind": "absence", "addresses": ["item_2"], "rests_on": []},
                    {"id": "3", "text": NO_RENEWAL, "kind": "absence", "addresses": ["item_3"], "rests_on": []},
                    {"id": "4", "text": IN_FORCE, "kind": "conclusion", "addresses": [], "rests_on": ["1"]},
                ], "parts": []})
            return super().__call__(messages, stage, response_format=response_format)

    model = Run(verdicts={"claim_1": {"contract_file": "supports"}})
    answer, state = completeness.check_and_correct(
        ANSWER, instruction=INSTRUCTION, contract=CONTRACT, evidence=EVIDENCE, policy=on, invoke=model,
        validate=lambda candidate: [], checkpoint=states.append,
    )
    assert answer == corrected and state["status"] == "complete" and state["corrections"] == 1
    assert [stage for stage, _pieces in model.calls] == [
        "completeness_claims", "completeness_claim_evidence", "completeness_claim_conclusions",
        "completeness_edit", "completeness_claims", "completeness_claim_evidence",
    ]
    assert "evidence" not in model.correction
    assert {"kind": "unsupported", "sentence": SUPPLIER} in model.correction["findings"]
    assert [item["id"] for item in state["requirements"]] == [
        "requested_content", "supported_claims", "information_limits",
    ]
    assert state["claim_counts"]["claim_count"] == 4 and state["claim_findings"] == []
    assert state["claim_counts"]["carried_claim_count"] == 3 and state["claim_counts"]["asked_claim_count"] == 1
    assert state["correction_actors"] == ["edit"]
    # What each call returned was saved as it arrived.
    assert any(isinstance(saved.get("claim_check"), dict) for saved in states)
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
