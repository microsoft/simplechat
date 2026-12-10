#!/usr/bin/env python3
# test_orchestration_stated_gaps_gather_again.py
"""
Functional test for answers that state a gap in what was gathered, after test run 18A.
Version: 1.0.145
Implemented in: 1.0.83

This test ensures that:

- an answer whose check says it met a requirement by stating a gap is put to the planner, and
  held when its plan gathers again, whether or not its other requirements were met. An answer
  that could be delivered with a difference stated, or with what the check could not confirm, is
  held like one whose check passed. When that plan cannot run, the next attempt delivers it from
  its saved check, with its note and no model call. FDA-10 turn 1 stated a gap, had a claim no
  source supported, and was delivered without gathering again;
- a requested item the answer says, even in part, that what was gathered does not hold is met by
  a stated gap. OWEB-05 and W-09 turn 1 gave one figure, said the others were not in the
  retrieved material, and were recorded as answered. It is read from the kinds the labels call
  assigns, the items each claim addresses and the evidence call's verdicts, never the wording;
- an answer that states a gap and is not held says why: on its report, in the turn's ledger and
  in the log.

In the full turns the models are the only stubs on the request's path; storage is in memory and
the network is blocked.
"""

import importlib
import json
import os
import sys
from copy import copy, deepcopy
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_contradictions_delivered import (  # noqa: E402
    NO_GEOMETRY, NOTES, TURN_REQUEST, _ask, _check_on, _format, _stored_steps, _turn_models,
)
from test_orchestration_deliverables import _claim_retry  # noqa: E402
from test_orchestration_gather_again import ON, _admit_as_if_the_plan_gathered  # noqa: E402
from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401 (fixtures)
from test_orchestration_reason_render_pipeline import narrative_io  # noqa: E402,F401 (fixture)
from test_support.app_stubs import APP_ROOT  # noqa: E402
from test_support.orchestration_harness_execution import compose_step, input_binding  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

claims = importlib.import_module("functions_claim_check")
completeness = importlib.import_module("functions_task_completeness")
progress = importlib.import_module("functions_orchestration_progress")
turn_ledger = importlib.import_module("functions_orchestration_turn_ledger")


# ------------------------------------------------------------------------------------------
# A stated gap is the check's own typed outcome (OWEB-05 and W-09 turn 1)
# ------------------------------------------------------------------------------------------

FIGURES = {"id": "i1", "what": "FY 2025 receipts, outlays and deficit", "shown": "What were the three figures?"}
CHART = {"id": "i2", "what": "A chart of the three figures", "shown": "Show them in a chart."}
FOUND = "The deficit was $1.775 trillion."
NOT_FOUND = "Not stated in the retrieved material"
SAID_OTHERWISE = "Receipts were $5.23 trillion."


def _claim(claim_id, kind, text, *, addresses=("i1",), where=None):
    return {
        "id": claim_id, "kind": kind, "text": text, "addresses": list(addresses), "rests_on": [],
        **({"where": where} if where else {}),
    }


def _requirements(claim_list, against=(), *, items=(FIGURES,), obligations=completeness.NARRATIVE_OBLIGATIONS):
    """The check's requirements for these claims, decided by its own rules.

    Each source claim is supported by the search result. A claim in ``against`` is one the
    search result says otherwise than. Every other claim is silent in every piece.
    """
    verdicts = {
        claim["id"]: (
            {"verdict": "contradicts", "piece": "search", "wording": SAID_OTHERWISE} if claim["id"] in against
            else {"verdict": "supports", "piece": "search", "wording": ""}
        )
        for claim in claim_list if claim["kind"] == "source" or claim["id"] in against
    }
    outcomes = claims.decide(claim_list, [verdicts], {}, basis="sources_only")
    addressed = {item_id for claim in claim_list for item_id in claim["addresses"]}
    requirements, _findings = claims.requirements_from_claims(
        claim_list, outcomes, list(items), addressed, obligations=obligations, stated_gaps=True,
    )
    return {item["id"]: item for item in requirements}


def test_an_item_the_answer_partly_states_as_not_found_is_met_by_a_stated_gap():
    """OWEB-05 and W-09 turn 1: one figure given and the others not found was recorded as answered."""
    print("Testing that a partly stated gap is a stated gap...")
    found = _claim("u1", "source", FOUND)
    receipts = _claim("u2", "absence", NOT_FOUND, where={"column": "Amount", "row": "Federal receipts"})
    outlays = _claim("u3", "absence", NOT_FOUND, where={"column": "Amount", "row": "Federal outlays"})
    requirements = _requirements([found, receipts, outlays])
    requested = requirements["requested_content"]
    assert (requested["status"], requested["met_by"]) == ("satisfied", "stated_gap")
    # What the planner is given: the answer's own statements of what was not found, in their places.
    assert requested["reason"] == (
        'For "FY 2025 receipts, outlays and deficit", the answer says the sources do not hold: '
        f'"{NOT_FOUND}" (Amount, Federal receipts); "{NOT_FOUND}" (Amount, Federal outlays).'
    )
    assert requirements["supported_claims"]["met_by"] == "answer"
    # The figure alone answers the item.
    alone = _requirements([found])["requested_content"]
    assert alone["met_by"] == "answer" and alone["reason"] == "Each of the 1 requested items is addressed by the answer."
    # A remark about coverage that addresses no requested item is not a gap in one.
    coverage = _claim("u4", "absence", "No page count was reported.", addresses=())
    assert _requirements([found, coverage])["requested_content"]["met_by"] == "answer"
    # A statement of what is missing that a piece says otherwise than is a difference, not a gap.
    contradicted = _requirements([found, receipts], against={"u2"})
    assert contradicted["requested_content"]["met_by"] == "answer"
    supported = contradicted["supported_claims"]
    assert (supported["status"], supported["met_by"]) == ("conflicting", "not_met")
    assert supported["differences"] == [
        f'The answer says "{NOT_FOUND}" (Amount, Federal receipts); a source says "{SAID_OTHERWISE}".'
    ]
    # Without the application's three obligations each requested item has its own requirement.
    drawn = _claim("u5", "source", "The chart shows the deficit.", addresses=("i2",))
    per_item = _requirements([found, receipts, drawn], items=(FIGURES, CHART), obligations=())
    assert (per_item["i1"]["met_by"], per_item["i2"]["met_by"]) == ("stated_gap", "answer")
    assert per_item["i1"]["reason"] == (
        f'For "FY 2025 receipts, outlays and deficit", the answer says the sources do not hold: '
        f'"{NOT_FOUND}" (Amount, Federal receipts).'
    )
    assert per_item["i2"]["reason"] == "A claim of the answer addresses this."
    # Not asked how a requirement was met, the check says nothing about it.
    outcomes = claims.decide([found, receipts], [{}], {}, basis="sources_only")
    plain, _findings = claims.requirements_from_claims(
        [found, receipts], outcomes, [FIGURES], {"i1"}, obligations=completeness.NARRATIVE_OBLIGATIONS,
        stated_gaps=False,
    )
    assert all("met_by" not in item for item in plain)
    print("Test passed!")


# ------------------------------------------------------------------------------------------
# An answer delivered with its gaps stated has its stated gaps (FDA-10 turn 1)
# ------------------------------------------------------------------------------------------

ANSWER = "Three sites are listed. The register does not give the 2025 figures."


def _whole_answer_check(other_status):
    """A check made on the whole answer with no correction allowed: one requirement met by a stated
    gap, and one the check left with ``other_status``."""
    reply = {"requirements": [
        {"id": "figures", "requirement": "Give the 2025 figures.", "status": "satisfied", "met_by": "stated_gap",
         "reason": "The answer says the register does not give them.", "evidence_refs": [],
         "answer_quote": "The register does not give the 2025 figures.", "aspect": "content",
         "gap_kind": "information_missing"},
        {"id": "sites", "requirement": "Name each site's owner.", "status": other_status, "met_by": "not_met",
         "reason": "Not settled.", "evidence_refs": [], "answer_quote": "", "aspect": "content", "gap_kind": ""},
    ]}
    policy = {
        **completeness.completeness_policy({"enable_chat_orchestration_gather_again": True}, "chat_orchestration"),
        "max_corrections": 0,
    }
    _answer, state = completeness.check_and_correct(
        ANSWER, instruction={"instruction": "Say what the register holds."},
        contract={"outputs": [{"name": "answer", "kind": "markdown-v1"}]}, evidence={},
        policy=policy, invoke=lambda messages, stage, response_format=None: json.dumps(reply),
        validate=lambda candidate: [],
    )
    return state


def test_an_answer_delivered_with_what_its_check_left_has_its_stated_gaps():
    print("Testing which checks say an answer states a gap...")
    stated = [{
        "id": "figures", "requirement": "Give the 2025 figures.",
        "reason": "The answer says the register does not give them.",
        # What would fill the gap, as the check typed it (from 1.0.132).
        "gap_kinds": ["information_missing"], "gap_deliverables": [],
    }]
    # Something asked for that is missing: the answer is delivered with that stated, and before
    # it is, it may be held to gather what it says the register does not give.
    missing = _whole_answer_check("missing")
    assert missing["status"] == "incomplete" and completeness.answer_deliverable_with_gaps(missing)
    assert completeness.stated_gap_requirements(missing) == stated
    # An answer the check made on the whole answer withholds is never held: it fails, as before.
    for status in ("unsupported", "conflicting"):
        withheld = _whole_answer_check(status)
        assert not completeness.answer_deliverable_with_gaps(withheld)
        assert completeness.stated_gap_requirements(withheld) == []
        # Under the claim check the same findings are delivered, with the note, and the answer is
        # held first.
        by_claims = deepcopy(withheld)
        by_claims["policy"][completeness.CLAIM_CHECK_POLICY_KEY] = True
        assert completeness.answer_deliverable_with_gaps(by_claims)
        assert completeness.stated_gap_requirements(by_claims) == stated
    # A broken format withholds the answer, and with it every gap it states.
    broken = {**missing, "deterministic_status": "failed"}
    assert completeness.stated_gap_requirements(broken) == []
    print("Test passed!")


# ------------------------------------------------------------------------------------------
# The whole turn: held, then delivered from its saved check (FDA-10 turn 1)
# ------------------------------------------------------------------------------------------

GAP = "The notes do not give the track's elevation."
HELD = f"{NO_GEOMETRY} {GAP}"
DIFFERENCE = f'The answer says "{NO_GEOMETRY}"; a source says "{NOTES}".'
GAP_REASON = f'For "A summary of the route", the answer says the sources do not hold: "{GAP}".'


def _gaps_on(harness):
    _check_on(harness)
    harness.settings.update(ON)


def _observations(context, run_id):
    """What the turn's ledger observed of an answer that states a gap, in this run."""
    return [
        (entry.get("outcome"), entry.get("rule"), entry.get("count"))
        for entry in turn_ledger.ledger_of(context).entries(kind="observation", run_id=run_id)
        if entry.get("code") == progress.ANSWER_STATES_GAP_CODE
    ]


def _logged(monkeypatch):
    composition = importlib.import_module("functions_orchestration_composition")
    logged = []
    real = composition.log_event

    def capture(message, *args, **kwargs):
        logged.append((message, kwargs.get("extra") or {}))
        return real(message, *args, **kwargs)

    monkeypatch.setattr(composition, "log_event", capture)
    return logged


def test_an_answer_with_a_difference_is_held_and_then_delivered_from_its_check(harness, monkeypatch):
    """FDA-10 turn 1: an answer that stated a gap and had another finding never gathered again."""
    print("Testing that an answer delivered with a difference is held to gather again...")
    _gaps_on(harness)
    _admit_as_if_the_plan_gathered(monkeypatch)
    _ask(harness, TURN_REQUEST)
    models = _turn_models(harness, [HELD, HELD], gaps={GAP})
    harness.create([compose_step()], replies=[models] * 12, final_response=input_binding("prepare", "answer"))
    execution = harness.prepare()
    execution.context.failure_followed = True
    # The planner's decision, as the route gives it once it has saved a plan that gathers again
    # (from 1.0.145; test_orchestration_gather_again covers the route's planning call).
    asked = []
    execution.context.gap_decider = lambda facts: asked.append(facts) or {"outcome": "gather", "gather_step_ids": ["look"]}
    execution.execute()

    parent = harness.read()
    assert parent["status"] == "failed", parent.get("failure")
    [row] = _stored_steps(harness)
    assert (row["status"], row["failure"]["code"]) == ("failed", progress.ANSWER_STATES_GAP_CODE)
    report = row["task_completeness"]
    # The check did not pass: a source says otherwise than one statement, and the answer step's
    # one correction wrote the same answer. The answer could be delivered with the difference
    # stated. Its check says it states a gap, so it is held first.
    assert (report["status"], report["reason_code"], report["corrections"]) == (
        "incomplete", "completeness_no_progress", 1,
    )
    by_id = {item["id"]: item for item in report["requirements"]}
    assert by_id["claims_hold"]["status"] == "conflicting" and by_id["claims_hold"]["differences"] == [DIFFERENCE]
    [item] = [entry for key, entry in by_id.items() if key != "claims_hold"]
    assert (item["status"], item["met_by"], item["reason"]) == ("satisfied", "stated_gap", GAP_REASON)
    # Held, not delivered: nothing says it was delivered, and the turn's ledger says it was held.
    assert "delivered_with_gaps" not in report and "gather_again_skipped" not in report
    assert _observations(execution.context, harness.run_id) == [("held", None, 1)]
    assert report["gap_decision"] == {"outcome": "gather", "round": 1, "gather_step_count": 1}
    # The planner was asked about the stated gap only; the difference is the note's.
    [facts] = asked
    assert [gap["id"] for gap in facts["gaps"]] == [item["id"]] and facts["round"] == 1
    calls = [_format(call) for call in harness.model_calls]
    assert calls == [None, "requested_items", "answer_part_labels", "claim_verdicts", "corrected_answer"]

    # When the plan cannot run, as when the turn's model calls are spent and the route offers no
    # revised plan, the same plan follows and delivers the held answer from its saved check.
    projection = {
        **harness.recovery.recovery_projection(parent),
        "can_revise_plan": False, "revised_plan_ready": False, "can_use_available_information": False,
    }
    assert projection["eligible"] is True
    decision, reason = progress.automatic_continuation(parent, projection, harness.settings)
    assert reason is None and decision["kind"] == "retry"
    refused = parent
    authorize = lambda: harness.bootstrap.read_owned_conversation("owner", "conversation-1")
    probe = copy(execution.context)
    probe.result_service = harness.services().results
    child = harness.recovery.prepare_retry(
        harness.run_id, "owner", {
            "conversation_id": "conversation-1", "submission_id": "deliver-held",
            "expected_version": refused["recovery_version"],
        },
        authorize=authorize, message_container=harness.messages,
        validate=lambda record: harness.recovery.validate_resume(
            record, probe, harness.settings, authorize, source_run_id=record["id"],
        ),
    )
    assert child["attempt_index"] == 2 and child["retry_scope"] == "check"

    logged = _logged(monkeypatch)
    harness.replies = []
    resumed = _claim_retry(harness, child)
    resumed.context.failure_followed = True
    resumed.execute()
    saved = harness.recovery._owned(child["id"], "owner", "conversation-1", authorize)
    assert saved["status"] == "completed", saved.get("failure")
    # The held answer, from its saved check: no model was called and it was not checked again.
    assert [_format(call) for call in harness.model_calls] == calls
    [delivered] = harness.run_store.list_run_steps(child["id"], "owner", "conversation-1")
    assert delivered["status"] == "completed" and not delivered.get("failure")
    report = delivered["task_completeness"]
    assert (report["status"], report["checks"], report["delivered_with_gaps"]) == ("incomplete", 1, True)
    # It states the same gap, and this attempt runs no round of the gap loop, so it may not hold it.
    assert (report["gather_again"], report["gather_again_skipped"]) == ("delivered", "not_first_attempt")
    assert _observations(resumed.context, child["id"]) == [("delivered", "not_first_attempt", 1)]
    [skipped] = [extra for message, extra in logged if "delivered without gathering again" in message]
    assert {key: skipped[key] for key in (
        "stage", "gather_again_skipped", "stated_gap_requirement_count", "attempt_index", "failure_followed",
        "check_status", "delivered_with_gaps",
    )} == {
        "stage": "gather_again", "gather_again_skipped": "not_first_attempt", "stated_gap_requirement_count": 1,
        "attempt_index": 2, "failure_followed": True, "check_status": "incomplete", "delivered_with_gaps": True,
    }
    # The reply is the answer, then the difference: information, never a failure.
    content = harness.assistant_messages()[-1]["content"]
    assert content.startswith(HELD)
    assert f"{completeness.DIFFERENCES_NOTE_HEADING}\n- {DIFFERENCE}" in content
    assert completeness.UNMET_NOTE_HEADING not in content
    print("Test passed!")


def test_an_answer_that_states_a_gap_and_is_not_held_says_why(harness, monkeypatch):
    """An attempt nothing follows delivers its answer at once, and the record says why."""
    print("Testing the record of an answer that states a gap and is not held...")
    _gaps_on(harness)
    _admit_as_if_the_plan_gathered(monkeypatch)
    logged = _logged(monkeypatch)
    _ask(harness, TURN_REQUEST)
    models = _turn_models(harness, [HELD, HELD], gaps={GAP})
    harness.create([compose_step()], replies=[models] * 12, final_response=input_binding("prepare", "answer"))
    execution = harness.prepare()
    execution.context.failure_followed = False
    execution.execute()

    saved = harness.read()
    assert saved["status"] == "completed", saved.get("failure")
    assert saved.get("attempt_index", 1) == 1 and not saved.get("retry_of_run_id")
    [row] = _stored_steps(harness)
    report = row["task_completeness"]
    assert report["delivered_with_gaps"] is True
    # Nothing follows this attempt, so it may not hold its answer: the record names that condition.
    assert (report["gather_again"], report["gather_again_skipped"]) == ("delivered", "not_followed")
    assert _observations(execution.context, harness.run_id) == [("delivered", "not_followed", 1)]
    [skipped] = [extra for message, extra in logged if "delivered without gathering again" in message]
    assert (skipped["attempt_index"], skipped["failure_followed"], skipped["check_status"]) == (1, False, "incomplete")
    content = harness.assistant_messages()[-1]["content"]
    assert content.startswith(HELD) and f"{completeness.DIFFERENCES_NOTE_HEADING}\n- {DIFFERENCE}" in content
    print("Test passed!")


def test_a_step_that_does_not_write_the_turns_answer_is_not_held(initialized_application):
    print("Testing why a step that states a gap is not held...")
    composition = importlib.import_module("functions_orchestration_composition")
    context = SimpleNamespace(
        run_id="run-1", conversation_id="conversation-1", turn_id="turn-1", completeness_final_step="answer",
        gather_again_admitted=True, attempt_index=1, failure_followed=True,
    )
    notes = {"step_id": "notes", "capability_id": "compose"}
    answer = {"step_id": "answer", "capability_id": "compose"}
    assert not progress.answer_is_held(context, notes) and progress.answer_is_held(context, answer)
    stated = [{"id": "figures", "requirement": "Give the 2025 figures.", "reason": "Not in the register."}]
    # The executor records why an attempt may not hold its answer; the record names that condition.
    for step, reason_not_admitted, expected in (
        (notes, None, composition.GAP_NOT_HELD_NOT_THE_TURNS_ANSWER),
        (answer, progress.GATHER_AGAIN_NO_GATHER_STEP, "no_gather_step"),
        (answer, progress.GATHER_AGAIN_NOT_FOLLOWED, "not_followed"),
    ):
        context.gather_again_reason = reason_not_admitted
        context.gather_again_admitted = reason_not_admitted is None
        report = {}
        reason = composition._gap_not_held(
            step, context, {"status": "complete"}, report, stated, delivered_with_gaps=False,
        )
        assert reason == report["gather_again_skipped"] == expected
        assert report["gather_again"] == composition.GATHER_AGAIN_DELIVERED == "delivered"
    assert _observations(context, "run-1") == [
        ("delivered", "not_the_turns_answer", 1), ("delivered", "no_gather_step", 1), ("delivered", "not_followed", 1),
    ]
    print("Test passed!")


def test_a_retained_final_report_that_states_a_gap_says_why_it_is_not_held(harness, narrative_io):
    """A final answer an earlier step made is never written again, so it is never held."""
    print("Testing a retained final report that states a gap...")
    harness.settings.update({"enable_chat_orchestration_completeness_check": True, **ON})

    def model_reply():
        if harness.model_calls[-1]["messages"][0]["content"].startswith("Independently check"):
            return json.dumps({"requirements": [{
                "id": "details", "requirement": "Retain every original finding, including the last item.",
                "status": "satisfied", "met_by": "stated_gap",
                "reason": "The report says the document gives no date for the last item.",
                "evidence_refs": ["records"], "answer_quote": "Complete finding 006.", "aspect": "content",
                "gap_kind": "information_missing",
            }]})
        return narrative_io["reply"]()

    harness.create([{
        "step_id": "analyze", "capability_id": "document_analyze",
        "arguments": {
            "document_ids": ["document-1"], "doc_scope": "personal",
            "analysis_prompt": "Retain every original finding, including the last item.",
        },
        "outputs": [
            {"name": "findings", "kind": "records-v1"},
            {"name": "coverage", "kind": "structured-v1"},
            {"name": "records", "kind": "records-v1"},
            {"name": "report", "kind": "markdown-v1"},
        ],
    }], replies=[model_reply] * 20, final_response=input_binding("analyze", "report"),
        seeds={"document_ids": ["document-1"], "doc_scope": "personal"},
        original_seeds={"document_ids": ["document-1"], "doc_scope": "personal"})
    execution = harness.prepare()
    execution.context.failure_followed = True
    execution.execute()
    assert harness.read()["status"] == "completed", harness.read().get("failure")
    [row] = _stored_steps(harness)
    report = row["task_completeness"]
    assert report["status"] == "complete" and [item["met_by"] for item in report["requirements"]] == ["stated_gap"]
    assert report["gather_again_skipped"] == "retained_final_answer"
    assert _observations(execution.context, harness.run_id) == [("delivered", "retained_final_answer", 1)]
    print("Test passed!")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
