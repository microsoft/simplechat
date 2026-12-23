#!/usr/bin/env python3
# test_orchestration_gap_loop.py
"""
Functional test for the gap loop: the planner decides whether another gather can fill a gap.
Version: 1.0.145
Implemented in: 1.0.145

This test ensures, on four saved runs of the run 21 review (every id a placeholder), that an
answer stating a gap in what was gathered is decided by the planner while the answer step
waits. A gap the planner says no gather can fill is delivered by the first attempt, with no
second one (OIG-11, FAA-02, TRE-14 were held, refused and delivered by a second attempt). A
plan that gathers nothing new is a finding the planner is given back, not a final refusal.
Another query of a source already read is new, so an aimed second web search holds the answer
for the next attempt (W-09 was delivered with ``nothing_new_to_gather``). That attempt carries
the round, asks again only after new sources, and records whether each gap closed.
"""

import importlib
import json
import os
import sys
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_harness_routes import modules  # noqa: E402,F401 (fixture)

ON = {
    "enable_chat_orchestration_reactive_loop": True, "enable_chat_orchestration_plan_revision": True,
    "enable_chat_orchestration_gather_again": True, "chat_orchestration_max_recovery_rounds": 3,
}
CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "orchestration_gap_loop_cases.json").read_text(encoding="utf-8")
)["cases"]
# The three answers run 21 held for a gap in the person's own records, and the rule the
# planner's plan was refused by. Each was delivered by a second attempt that ran nothing new.
HELD = {"oig11": "no_new_gather_step", "faa02": "gather_reads_nothing_new", "tre14": "no_new_gather_step"}


def _seconds(start, end):
    return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()


def _final(case):
    return case["plan"]["final_response"]["step_id"]


def _answer_row(case, attempt=0):
    return next(row for row in case["attempts"][attempt]["steps"] if row["step_id"] == _final(case))


def _check_state(case):
    """The first attempt's answer check, as its step row kept it."""
    report = _answer_row(case)["task_completeness"]
    return {"status": report["status"], "requirements": deepcopy(report["requirements"])}


def _mid_attempt(case):
    """The first attempt as it is saved while its answer step waits for the decision."""
    rows = deepcopy(case["attempts"][0]["steps"])
    for row in rows:
        if row["step_id"] == _final(case):
            for name in ("failure", "task_completeness", "summary"):
                row.pop(name, None)
            row["status"] = "running"
    return {
        "id": case["attempts"][0]["run_id"], "conversation_id": "conv-case", "turn_id": "turn-case",
        "status": "running", "attempt_index": 1, "seeds": {}, "plan": deepcopy(case["plan"]),
        "execution_steps": rows,
    }


def _gathered(case, sources=None):
    """What each gather step of the first attempt returned: the count its summary gives."""
    loop = importlib.import_module("functions_gap_loop")
    evidence = {}
    for step in case["plan"]["steps"]:
        if step["role"] != "gather":
            continue
        count = (sources or {}).get(step["step_id"], 4)
        evidence[step["step_id"]] = loop.gathered_evidence([
            {"url": f"https://source.test/{step['step_id']}/{index}"} for index in range(count)
        ])
    return evidence


class _Decider:
    """The planner's decision, as the route returns it; records what it was given."""

    def __init__(self, decision):
        self.decision, self.asked = decision, []

    def __call__(self, facts):
        self.asked.append(deepcopy(facts))
        return deepcopy(self.decision)


def _context(case, decider, **updates):
    progress = importlib.import_module("functions_orchestration_progress")
    reason = progress.gather_again_decision(
        ON, case["plan"]["steps"], attempt_index=1, followed=True, final_step_id=_final(case),
    )
    return SimpleNamespace(
        run_id=case["attempts"][0]["run_id"], conversation_id="conv-case", turn_id="turn-case",
        completeness_final_step=_final(case), attempt_index=1, failure_followed=True,
        gather_again_reason=reason, gather_again_admitted=reason is None, gap_round=None,
        gather_evidence=_gathered(case), gap_decider=decider, step_budget_paused=[0.0], **updates,
    )


def _answer_step(case):
    return next(step for step in case["plan"]["steps"] if step["step_id"] == _final(case))


def _hold_point(case, decider, emit=None, **updates):
    composition = importlib.import_module("functions_orchestration_composition")
    completeness = importlib.import_module("functions_task_completeness")
    context = _context(case, decider, **updates)
    state = _check_state(case)
    report = deepcopy(_answer_row(case)["task_completeness"])
    report.pop("gather_again", None)
    report.pop("gather_again_new", None)
    report.pop("gather_again_skipped", None)
    held = composition._gap_step(
        _answer_step(case), context, state, report, completeness.stated_gap_requirements(state),
        delivered_with_gaps=False, emit=emit,
    )
    return held, report, context


def _answer_again(case):
    """The plan run 21's planner wrote for OIG-11 and TRE-14: the answer step, written again."""
    plan = deepcopy(case["plan"])
    final = _final(case)
    again = deepcopy(_answer_step(case))
    again["step_id"] = f"{final}_v2"
    plan["steps"] = [step for step in plan["steps"] if step["step_id"] != final] + [again]
    plan["final_response"] = {**plan["final_response"], "step_id": again["step_id"]}
    return plan


def _with_gather(case, step):
    """The approved plan with one more gather step, and the answer step reading it as well."""
    plan = _answer_again(case)
    answer = plan["steps"][-1]
    answer["inputs"] = {
        **answer["inputs"],
        step["step_id"]: {
            "allow_partial": False,
            "binding": {**plan["final_response"], "step_id": step["step_id"], "output_name": step["outputs"][0]["name"]},
        },
    }
    answer["depends_on"] = sorted({*answer["depends_on"], step["step_id"]})
    plan["steps"] = plan["steps"][:-1] + [step, answer]
    return plan


def _revision(case, **options):
    successor = importlib.import_module("functions_orchestration_plan_successor")
    completeness = importlib.import_module("functions_task_completeness")
    loop = importlib.import_module("functions_gap_loop")
    record = _mid_attempt(case)
    kept = {row["step_id"] for row in record["execution_steps"] if row["status"] == "completed"}
    gaps = loop.information_gaps(completeness.stated_gap_requirements(_check_state(case)))
    return successor.PlanRevision(
        record, record["execution_steps"], kept, round_number=1, round_limit=3,
        gap={"step_id": _final(case), "gaps": gaps, "gathered": _gathered(case)}, **options,
    )


# ------------------------------------------------------------------------------------------
# What a gather returned, and whether a gap closed
# ------------------------------------------------------------------------------------------

def test_what_a_gather_returned_is_counted_by_the_identity_of_each_source(modules):
    print("Testing the evidence a gather step returned...")
    loop = importlib.import_module("functions_gap_loop")
    pages = [{"url": "https://source.test/a", "title": "A"}, {"url": "https://source.test/b", "title": "B"}]
    excerpt = {"document_id": "doc-01", "citation_id": "doc-01_3", "page_number": 2, "file_name": "plan.pdf"}
    facts = loop.gathered_evidence([*pages, excerpt, "not a citation"])
    assert facts["sources"] == 3 and len(facts["keys"]) == 3
    # A title, a file name or a score is not identity: the same page is the same source.
    assert loop.gathered_evidence([{**pages[0], "title": "Another title"}])["keys"] == [
        key for key in loop.gathered_evidence(pages[:1])["keys"]
    ]
    # Digests only: no address, title or text is kept.
    assert "source.test" not in json.dumps(facts) and "plan.pdf" not in json.dumps(facts)
    assert loop.gathered_evidence(None) == {"sources": 0, "keys": []}

    # A round keeps what every gather of the turn returned, and the digests it has seen.
    first = {"find": loop.gathered_evidence(pages[:1])}
    round_one = loop.gap_round_facts(1, ["find_again"], [{"id": "i1"}, {"no": "id"}], first)
    assert round_one == {
        "round": 1, "gather_step_ids": ["find_again"], "gap_ids": ["i1"], "anchors": {},
        "evidence": first, "seen": first["find"]["keys"],
    }
    # The round's gather returned a page the turn had not: new evidence. The same page is not.
    assert loop.returned_new_evidence(round_one, {**first, "find_again": loop.gathered_evidence(pages)}) is True
    assert loop.returned_new_evidence(round_one, {**first, "find_again": loop.gathered_evidence(pages[:1])}) is False
    # A step outside the round, or a round that did not run, returned nothing for the round.
    assert loop.returned_new_evidence(round_one, {"other": loop.gathered_evidence(pages)}) is False
    assert loop.returned_new_evidence(None, first) is False
    # The next round keeps the earlier rounds' evidence.
    round_two = loop.gap_round_facts(
        2, ["find_more"], [{"id": "i1"}], {"find_again": loop.gathered_evidence(pages)}, earlier=round_one,
    )
    assert set(round_two["evidence"]) == {"find", "find_again"}
    assert set(round_two["seen"]) == set(loop.gathered_evidence(pages)["keys"])
    print("Test passed!")


def test_each_gap_a_round_set_out_to_fill_is_recorded_closed_open_or_not_checked(modules):
    print("Testing the closure of each gap...")
    loop = importlib.import_module("functions_gap_loop")
    gap_round = {"round": 1, "gap_ids": ["i1", "i2"]}
    met = lambda gap_id, met_by: {"id": gap_id, "status": "satisfied", "met_by": met_by,
                                  **({"gap_kinds": ["information_missing"]} if met_by == "stated_gap" else {})}
    assert loop.gap_closure(gap_round, [met("i1", "answer"), met("i2", "stated_gap")]) == [
        {"id": "i1", "outcome": "closed"}, {"id": "i2", "outcome": "open"},
    ]
    # A check of the application's three obligations lists ids of its own: with no information
    # gap stated and every requirement met, each gap closed; with one stated, it is not known.
    obligations = [met("requested_content", "answer"), met("supported_claims", "answer")]
    assert {item["outcome"] for item in loop.gap_closure(gap_round, obligations)} == {"closed"}
    stated = [met("requested_content", "stated_gap"), met("supported_claims", "answer")]
    assert {item["outcome"] for item in loop.gap_closure(gap_round, stated)} == {"not_checked"}
    assert loop.gap_closure(None, obligations) == []
    with pytest.raises(ValueError):
        loop.gap_decision("held")
    assert loop.gap_decision("cannot_be_filled", reason="needs_the_person", code=None) == {
        "outcome": "cannot_be_filled", "reason": "needs_the_person",
    }
    print("Test passed!")


def test_a_claim_item_gap_is_found_again_by_what_it_covers_in_the_next_check(modules):
    print("Testing OIG-11's gap against a check that lists its items again...")
    loop = importlib.import_module("functions_gap_loop")
    claims = importlib.import_module("functions_claim_check")
    completeness = importlib.import_module("functions_task_completeness")
    case = CASES["oig11"]
    # The parts of the person's request, numbered by the server from their own words as every
    # check of the turn numbers them, and the plan's deliverable.
    units, _marked = claims.number_answer(case["user_message"], prefix="r")
    parts = [unit["id"] for unit in units]
    assert parts
    deliverable = case["plan"]["deliverables"][0]["id"]
    # Run 21's check listed the request as one claim item, i1, and met it only by stating the gap.
    first = _check_state(case)
    [gap] = loop.information_gaps(completeness.stated_gap_requirements(first))
    assert gap["id"] == "i1"
    items = [{"id": "i1", "what": gap["requirement"], "request_parts": parts, "deliverables": [deliverable]}]
    anchors = loop.gap_anchors(["i1", "claims_hold"], items)
    assert anchors == {"i1": {"request_parts": parts, "deliverables": [deliverable]}}
    gap_round = loop.gap_round_facts(1, ["read_comments_again"], [gap], {}, anchors=anchors)
    assert gap_round["anchors"] == anchors

    def row(item_id, met_by):
        return {"id": item_id, "requirement": "-", "status": "satisfied", "met_by": met_by,
                **({"gap_kinds": ["information_missing"]} if met_by == "stated_gap" else {})}

    # The next attempt's check lists the request again, as two items in an order of its own: its
    # i1, the statements the file supports, met by the answer; its i2, the statements still
    # challenged, met again only by stating the gap. Matched by id, the gap reads closed.
    listed = [
        {"id": "i1", "what": "Statements the file supports", "request_parts": parts, "deliverables": [deliverable]},
        {"id": "i2", "what": "Statements still challenged in the comments", "request_parts": parts,
         "deliverables": [deliverable]},
    ]
    again = [row("i1", "answer"), row("i2", "stated_gap"), row("claims_hold", "answer")]
    assert loop.gap_closure({**gap_round, "anchors": {}}, again, listed) == [{"id": "i1", "outcome": "closed"}]
    # Matched by what it covers, it is open: one of the items covering it states the gap again.
    assert loop.gap_closure(gap_round, again, listed) == [{"id": "i1", "outcome": "open"}]
    # Closed only when every item covering it is met by the answer itself.
    met = [row("i1", "answer"), row("i2", "answer"), row("claims_hold", "answer")]
    assert loop.gap_closure(gap_round, met, listed) == [{"id": "i1", "outcome": "closed"}]
    # A check whose items cover none of what the gap covered does not say, while it states a gap.
    elsewhere = [{"id": "i1", "what": "Another part", "request_parts": [], "deliverables": ["other"]}]
    assert loop.gap_closure(gap_round, [row("i1", "stated_gap")], elsewhere) == [
        {"id": "i1", "outcome": "not_checked"},
    ]
    # A narrative answer's fixed obligation is no claim item: it keeps its id, and is matched by it.
    narrative = loop.gap_round_facts(1, ["find_more"], [{"id": "requested_content"}], {}, anchors=loop.gap_anchors(
        ["requested_content"], listed,
    ))
    assert narrative["anchors"] == {}
    assert loop.gap_closure(narrative, [row("requested_content", "answer")], listed) == [
        {"id": "requested_content", "outcome": "closed"},
    ]
    # The answer step gives the planner's decider what the gap covers, which the round saves.
    composition = importlib.import_module("functions_orchestration_composition")
    decider = _Decider({"outcome": "cannot_be_filled", "reason": "sources_read_in_full"})
    state = {**first, "claim_items": items}
    composition._gap_step(
        _answer_step(case), _context(case, decider), state, {}, completeness.stated_gap_requirements(state),
        delivered_with_gaps=False,
    )
    assert decider.asked[0]["anchors"] == anchors
    print("Test passed!")


# ------------------------------------------------------------------------------------------
# Run 21: three answers held for gaps in the person's own records
# ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", sorted(HELD))
def test_the_saved_case_was_held_refused_and_delivered_by_a_second_attempt(modules, name):
    """Before 1.0.145, from the saved run: the cost this change removes."""
    print(f"Testing what run 21 did with {name}...")
    case = CASES[name]
    first, second = case["attempts"]
    report = _answer_row(case)["task_completeness"]
    assert (first["status"], first["failure"]["code"]) == ("failed", "answer_states_gap")
    assert report["gather_again"] == "held"
    # The server's rule: the web was unused, so it counted as something new to gather.
    assert report["gather_again_new"]["unread_sources"] == []
    assert "web_search" in report["gather_again_new"]["unused_capabilities"]
    refusal = next(entry for entry in case["ledger"] if entry["kind"] == "recovery" and entry["author"] == "planner")
    assert (refusal["outcome"], refusal["rule"]) == ("not_accepted", HELD[name])
    # The second attempt reused every read and delivered the same answer from its saved check.
    assert second["status"] == "completed"
    assert all(row["status"] == "completed" for row in second["steps"])
    assert _answer_row(case, 1)["task_completeness"]["gather_again_skipped"] == "not_first_attempt"
    assert 40 < _seconds(first["completed_at"], second["completed_at"]) < 300
    print("Test passed!")


@pytest.mark.parametrize("name", sorted(HELD))
def test_a_gap_the_planner_says_no_gather_can_fill_is_delivered_by_the_first_attempt(modules, name):
    print(f"Testing the planner's decision on {name} while its answer waits...")
    progress = importlib.import_module("functions_orchestration_progress")
    turn_ledger = importlib.import_module("functions_orchestration_turn_ledger")
    case = CASES[name]
    # Admitted exactly as before: the plan has a step that gathers, and no step after the answer.
    assert progress.gather_again_decision(
        ON, case["plan"]["steps"], attempt_index=1, followed=True, final_step_id=_final(case),
    ) is None
    decider = _Decider({"outcome": "cannot_be_filled", "reason": "sources_read_in_full"})
    # What the person sees on the answer step, and how many times the planner had been asked
    # when it was sent.
    events = []
    held, report, context = _hold_point(case, decider, emit=lambda event: events.append((len(decider.asked), event)))
    composition = importlib.import_module("functions_orchestration_composition")
    # The answer step says why it waits, before the planner is asked: in run 21 the decision's
    # context and calls took 30 to 40 seconds, with nothing new on the step.
    [(asked_before, event)] = events
    assert asked_before == 0
    assert (event["step_id"], event["phase"], event["summary"]) == (
        _final(case), "running", composition.GAP_DECISION_SUMMARY,
    )
    # Delivered now, with the gap stated: nothing is held, and nothing follows the attempt.
    assert held is None
    assert (report["gather_again"], report["gather_again_skipped"]) == ("delivered", "cannot_be_filled")
    assert report["gap_decision"] == {"outcome": "cannot_be_filled", "round": 1, "reason": "sources_read_in_full"}
    # The planner was asked once, with the gap and what each gather returned.
    [asked] = decider.asked
    assert (asked["step_id"], asked["round"], asked["earlier"]) == (_final(case), 1, None)
    stated = _check_state(case)["requirements"][0]
    assert [gap["id"] for gap in asked["gaps"]] == [stated["id"]]
    assert asked["gaps"][0]["requirement"] == stated["requirement"]
    assert set(asked["gathered"]) == {step["step_id"] for step in case["plan"]["steps"] if step["role"] == "gather"}
    [entry] = [
        entry for entry in turn_ledger.ledger_of(context).entries(kind="observation")
        if entry.get("code") == progress.ANSWER_STATES_GAP_CODE
    ]
    assert (entry["outcome"], entry["rule"]) == ("delivered", "cannot_be_filled")
    print("Test passed!")


@pytest.mark.parametrize("name", sorted(HELD))
def test_the_planner_is_given_the_gap_and_what_each_step_returned(modules, name):
    print(f"Testing what the planner reads about {name}'s gap...")
    case = CASES[name]
    given = _revision(case).context()
    gap = given["gap"]
    stated = _check_state(case)["requirements"][0]
    assert gap["answer_step_id"] == _final(case)
    assert gap["the_answer_met_these_only_by_stating_what_was_not_found"] == [{
        "id": stated["id"], "requirement": stated["requirement"], "what_the_check_found": stated["reason"],
        "gap_kinds": ["information_missing"],
    }]
    assert gap["cannot_be_filled_reasons"] == ["sources_read_in_full", "not_in_reachable_sources", "needs_the_person"]
    assert (gap["round"], gap["last_round"]) == (1, 3)
    # Every completed step is there, a gather with how many sources it returned; the answer
    # that waits is the failed step, and nothing else is.
    completed = {step["step_id"]: step for step in given["completed_steps"]}
    assert set(completed) == {step["step_id"] for step in case["plan"]["steps"]} - {_final(case)}
    for step in case["plan"]["steps"]:
        if step["role"] == "gather":
            assert completed[step["step_id"]]["sources_returned"] == 4
    assert [(step["step_id"], step["failure"]["code"]) for step in given["failed_steps"]] == [
        (_final(case), "answer_states_gap"),
    ]
    assert "held_answer" not in given
    print("Test passed!")


@pytest.mark.parametrize("name", ["oig11", "tre14"])
def test_a_plan_that_writes_the_answer_again_is_a_finding_the_planner_is_given_back(modules, name):
    """OIG-11 and TRE-14: the refused plan is now corrected, not final."""
    print(f"Testing the plan {name}'s planner wrote in run 21...")
    schema = importlib.import_module("functions_orchestration_schema")
    planner = importlib.import_module("functions_orchestration_planner")
    case = CASES[name]
    revision = _revision(case)
    # The whole check a plan given for the gap passes, inside the planner's correction.
    with pytest.raises(schema.PlanValidationError) as refused:
        revision.check(_answer_again(case))
    error = refused.value
    assert (error.code, error.rule) == ("plan_revision_invalid", "no_new_gather_step")
    assert error.diagnostics == {"successor_rule": "no_new_gather_step"}
    assert error.feedback["cannot_be_filled_reasons"] == [
        "sources_read_in_full", "not_in_reachable_sources", "needs_the_person",
    ]
    gathers = sorted(step["step_id"] for step in case["plan"]["steps"] if step["role"] == "gather")
    assert error.feedback["completed_gather_steps"] == gathers
    assert revision.new_gather == []
    # The correction names both ways on: another gather, or the reply that none can fill it.
    message = planner.plan_repair_message(error)
    assert "cannot_be_filled" in message and "no_new_gather_step" in message
    # The same read again, under a new step id, reads what was read.
    first = next(step for step in case["plan"]["steps"] if step["role"] == "gather")
    with pytest.raises(schema.PlanValidationError) as refused:
        revision.check(_with_gather(case, {**deepcopy(first), "step_id": f"{first['step_id']}_v2"}))
    assert refused.value.rule == "no_new_gather_step"
    print("Test passed!")


def test_faa02s_second_read_of_the_same_documents_is_new_now(modules):
    """FAA-02: the planner's corrected plan searched the rules again; it was refused as nothing new."""
    print("Testing another query of documents FAA-02 already read...")
    case = CASES["faa02"]
    revision = _revision(case)
    read = deepcopy(next(step for step in case["plan"]["steps"] if step["role"] == "gather"))
    read["step_id"] = "read_delay_rules_for_date"
    read["arguments"] = {**read["arguments"], "query": "delay records for 2026-12-08"}
    plan = _with_gather(case, read)
    revision.check(plan)
    assert revision.new_gather == ["read_delay_rules_for_date"]
    # It reads only what the approved plan reads, so it runs without waiting for the person.
    assert revision.wider == {}
    print("Test passed!")


# ------------------------------------------------------------------------------------------
# W-09: one web search missed what was asked, and the answer was delivered at once
# ------------------------------------------------------------------------------------------

AIMED = {
    "step_id": "find_deficit_totals", "capability_id": "web_search", "role": "gather",
    "title": "Find the annual deficit totals", "rationale": "The first search did not return them.",
    "enabled": True, "optional": False, "status": "pending", "estimated_cost": "low",
    "depends_on": [], "inputs": {}, "arguments": {"query": "Treasury annual federal deficit total fiscal years 2022 2023 2024 2025"},
}


def _aimed(case):
    step = deepcopy(AIMED)
    first = next(item for item in case["plan"]["steps"] if item["step_id"] == "find_official_deficits")
    step["outputs"] = deepcopy(first["outputs"])
    return step


def test_w09_was_delivered_with_a_gap_one_more_search_could_fill(modules):
    """Before 1.0.145, from the saved run."""
    print("Testing what run 21 did with W-09...")
    case = CASES["w09"]
    [attempt] = case["attempts"]
    report = _answer_row(case)["task_completeness"]
    assert attempt["status"] == "completed"
    assert (report["gather_again"], report["gather_again_skipped"]) == ("delivered", "nothing_new_to_gather")
    assert report["requirements"][0]["met_by"] == "stated_gap"
    assert "FY 2022 through FY 2025" in report["requirements"][0]["reason"]
    assert [step["capability_id"] for step in case["plan"]["steps"] if step["role"] == "gather"] == ["web_search"]
    print("Test passed!")


def test_w09_is_held_for_an_aimed_second_web_search(modules):
    print("Testing W-09 under the gap loop...")
    loop = importlib.import_module("functions_gap_loop")
    case = CASES["w09"]
    # The planner's plan: another query of the web, which the attempt already searched.
    revision = _revision(case)
    plan = _with_gather(case, _aimed(case))
    revision.check(plan)
    assert revision.new_gather == ["find_deficit_totals"]
    # The web is what the approved plan searched, so the plan runs without the person's approval.
    assert revision.wider == {}
    # The decision holds the answer for the next attempt.
    decider = _Decider({"outcome": "gather", "gather_step_ids": ["find_deficit_totals"]})
    held, report, _context_ = _hold_point(case, decider)
    assert held["status"] == "failed" and held["failure"]["code"] == "answer_states_gap"
    assert report["gather_again"] == "held"
    assert report["gap_decision"] == {"outcome": "gather", "round": 1, "gather_step_count": 1}
    # What is saved with the plan, for the attempt that runs it.
    [asked] = decider.asked
    gap_round = loop.gap_round_facts(1, revision.new_gather, asked["gaps"], asked["gathered"])
    assert gap_round["gap_ids"] == ["requested_content"]
    assert gap_round["gather_step_ids"] == ["find_deficit_totals"]
    assert set(gap_round["evidence"]) == {"find_official_deficits"}
    print("Test passed!")


def test_the_next_attempt_runs_the_round_and_asks_again_only_after_new_sources(modules):
    print("Testing the attempt that runs W-09's second search...")
    progress = importlib.import_module("functions_orchestration_progress")
    loop = importlib.import_module("functions_gap_loop")
    case = CASES["w09"]
    plan = _with_gather(case, _aimed(case))
    gathered = _gathered(case)
    gap_round = loop.gap_round_facts(1, ["find_deficit_totals"], [{"id": "requested_content"}], gathered)
    decide = lambda attempt, settings=ON, current=gap_round: progress.gather_again_decision(
        settings, plan["steps"], attempt_index=attempt, followed=True,
        final_step_id=plan["final_response"]["step_id"], gap_round=current,
    )
    # The round's attempt may hold its answer again, within the round limit.
    assert decide(2) is None
    assert decide(3, {**ON, "chat_orchestration_max_recovery_rounds": 2}) == "no_rounds"
    # A later attempt that runs no round is the one that delivers.
    assert decide(2, current=None) == "not_first_attempt"

    # Its answer still states the gap: asked again only when the second search returned new pages.
    answer = {**_answer_step(case), "step_id": plan["final_response"]["step_id"]}
    same = {**gathered, "find_deficit_totals": gathered["find_official_deficits"]}
    decider = _Decider({"outcome": "cannot_be_filled", "reason": "not_in_reachable_sources"})
    composition = importlib.import_module("functions_orchestration_composition")
    completeness = importlib.import_module("functions_task_completeness")
    state = _check_state(case)
    events = []

    def at_answer(evidence):
        context = SimpleNamespace(
            run_id="run_w09_2", conversation_id="conv-case", turn_id="turn-case",
            completeness_final_step=answer["step_id"], attempt_index=2, failure_followed=True,
            gather_again_reason=None, gather_again_admitted=True, gap_round=deepcopy(gap_round),
            gather_evidence=evidence, gap_decider=decider, step_budget_paused=[0.0],
        )
        report = {}
        held = composition._gap_step(
            answer, context, state, report, completeness.stated_gap_requirements(state), delivered_with_gaps=False,
            emit=events.append,
        )
        return held, report

    held, report = at_answer(same)
    # Not asked, so the step says nothing about a decision.
    assert held is None and decider.asked == [] and events == []
    assert (report["gather_again_skipped"], report["gap_decision"]["outcome"]) == ("no_new_evidence", "no_new_evidence")
    assert report["gap_decision"]["round"] == 2
    # The gap is recorded as still open: the check met it again only by stating it.
    assert report["gap_closure"] == {"round": 1, "gaps": [{"id": "requested_content", "outcome": "open"}]}

    new = {**gathered, "find_deficit_totals": loop.gathered_evidence([{"url": "https://source.test/totals"}])}
    held, report = at_answer(new)
    [asked] = decider.asked
    assert [event["summary"] for event in events] == [composition.GAP_DECISION_SUMMARY]
    assert (asked["round"], asked["earlier"]["round"]) == (2, 1)
    assert report["gap_decision"] == {"outcome": "cannot_be_filled", "round": 2, "reason": "not_in_reachable_sources"}

    # The second search found the totals: the check met the requirement by the answer itself.
    closed = deepcopy(state)
    closed["requirements"][0].update(met_by="answer")
    closed["requirements"][0].pop("gap_kinds", None)
    context = SimpleNamespace(
        run_id="run_w09_2", conversation_id="conv-case", turn_id="turn-case",
        completeness_final_step=answer["step_id"], attempt_index=2, failure_followed=True,
        gather_again_reason=None, gather_again_admitted=True, gap_round=deepcopy(gap_round),
        gather_evidence=new, gap_decider=decider, step_budget_paused=[0.0],
    )
    report = {}
    assert composition._gap_step(answer, context, closed, report, [], delivered_with_gaps=False) is None
    assert report["gap_closure"] == {"round": 1, "gaps": [{"id": "requested_content", "outcome": "closed"}]}
    assert "gap_decision" not in report
    print("Test passed!")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
