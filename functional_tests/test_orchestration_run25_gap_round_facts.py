#!/usr/bin/env python3
# test_orchestration_run25_gap_round_facts.py
"""
Functional test for what the planner is given when it decides about a gap an answer states.
Version: 1.0.253
Implemented in: 1.0.253

This test ensures, on the four saved attempts of one turn of test run 25 (OWEB-09, reduced to
step ids, codes, counts and verdicts), that the planner is given every statement of what was not
found with the inputs the check named as showing it, how each input of the answer was read, and
the turn's earlier rounds: what each gather returned, how much of it was new to the turn, and what
became of each gap. In that run it was given one text of three quotes "and 15 more" and nothing of
the rounds before, and chose another web search three times. The rule that asks it again only
after new sources is unchanged.
"""

import importlib
import json
import os
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from test_orchestration_gather_again_new_gather import (  # noqa: E402
    GAPS, GATHERED, NEW_READ, _decide,
)
from test_orchestration_harness_routes import modules  # noqa: E402,F401 (fixture)

claims = importlib.import_module("functions_claim_check")
completeness = importlib.import_module("functions_task_completeness")
loop = importlib.import_module("functions_gap_loop")

ATTEMPTS = json.loads(
    (Path(__file__).parent / "fixtures" / "orchestration_run25_gap_rounds_saved_attempts.json").read_text(
        encoding="utf-8")
)["attempts"]
# Statements of what was not found by the step whose result shows them, per saved attempt.
BY_STEP = [
    {"analyze_site_documents": 6, "find_fda_iom": 4, "not_attributed": 1, "read_complaints": 4, "read_deviations": 3},
    {"analyze_site_documents": 5, "not_attributed": 1, "read_complaints": 2, "verify_fda_iom_references": 3},
    {"analyze_site_documents": 4, "locate_precise_fda_iom_sections": 1, "not_attributed": 2, "read_complaints": 3},
    {"analyze_site_documents": 3, "not_attributed": 3},
]


def _requirements(saved):
    """The requirements the check makes from a saved attempt's absence claims and their verdicts."""
    parts = [
        {"id": item["part"], "kind": "absence", "text": f"Placeholder statement {item['part']}.",
         "units": [item["part"]], "addresses": item["addresses"], "rests_on": []}
        for item in saved["absence_claims"]
    ]
    verdicts = [
        {item["part"]: {**verdict, "wording": ""}}
        for item in saved["absence_claims"] for verdict in item["verdicts"]
    ]
    outcomes = claims.decide(parts, verdicts, {}, basis="sources")
    items = [{**item, "what": "A reading list.", "shown": "A reading list.", "delivered": []} for item in saved["claim_items"]]
    requirements, _findings = claims.requirements_from_claims(
        parts, outcomes, items, {item["id"] for item in items}, obligations=(), stated_gaps=True,
        deliverables={"answer": "answer"},
    )
    return requirements


def _gaps(saved):
    return loop.information_gaps(completeness.stated_gap_requirements(
        {"status": "complete", "requirements": _requirements(saved)},
    ))


def _answer(saved):
    return next(step for step in saved["steps"] if step["step_id"] == saved["answer_step_id"])


def _gathered(saved, gap_round):
    """What each gather step of the turn returned until this attempt's answer, as the executor has it."""
    gathered = deepcopy((gap_round or {}).get("evidence") or {})
    gathered.update({row["step_id"]: row["gathered"] for row in saved["rows"] if row.get("gathered")})
    return gathered


def _replay():
    """The turn's decisions in order, with the round each saves carried to the next attempt."""
    composition = importlib.import_module("functions_orchestration_composition")
    successor = importlib.import_module("functions_orchestration_plan_successor")
    gap_round, decisions = None, []
    for saved in ATTEMPTS:
        gathered, asked = _gathered(saved, gap_round), []
        state = {"status": "complete", "requirements": _requirements(saved), "claim_items": saved["claim_items"]}
        context = SimpleNamespace(
            run_id="run-case", conversation_id="conversation-case", turn_id="turn-case",
            completeness_final_step=saved["answer_step_id"], attempt_index=saved["attempt"], failure_followed=True,
            gather_again_reason=None, gather_again_admitted=True, gap_round=deepcopy(gap_round),
            gather_evidence=gathered, step_budget_paused=[0.0],
            gap_decider=lambda request, asked=asked: asked.append(request) or {
                "outcome": "cannot_be_filled", "reason": "sources_read_in_full",
            },
        )
        answer, report = {**_answer(saved)}, {}
        composition._gap_step(
            answer, context, state, report, completeness.stated_gap_requirements(state), delivered_with_gaps=False,
        )
        [request] = asked
        rounds = loop.turn_rounds(request["earlier"], request["gathered"], request["closure"], request["statements"])
        revision = successor.PlanRevision(
            {"plan": {"steps": saved["steps"]}, "attempt_index": saved["attempt"], "seeds": {}},
            saved["rows"], {row["step_id"] for row in saved["rows"] if row["status"] == "completed"},
            round_number=request["round"], round_limit=3,
            gap={"step_id": request["step_id"], "gaps": request["gaps"], "gathered": request["gathered"],
                 **({"rounds": rounds} if rounds else {})},
        )
        decisions.append({"request": request, "report": report, "gap": revision.context()["gap"]})
        if saved["saved_round"]:
            gap_round = loop.gap_round_facts(
                request["round"], saved["saved_round"]["gather_step_ids"], request["gaps"], request["gathered"],
                earlier=request["earlier"], anchors=request["anchors"], rounds=rounds, statements=request["statements"],
            )
            decisions[-1]["round"] = gap_round
    return decisions


def test_every_statement_reaches_the_planner_with_the_inputs_that_show_it(modules):
    print("Testing the statements of the saved attempts...")
    for saved, decision, expected in zip(ATTEMPTS, _replay(), BY_STEP):
        [gap] = decision["gap"]["the_answer_met_these_only_by_stating_what_was_not_found"]
        count = len(saved["absence_claims"])
        # The report's text still quotes three; the planner is given them all.
        assert f"; and {count - 3} more" in gap["what_the_check_found"]
        assert gap["statement_count"] == len(gap["statements"]) == count and "statements_not_all_listed" not in gap
        assert gap["statements_not_attributed"] == expected["not_attributed"]
        for statement, claim in zip(gap["statements"], saved["absence_claims"]):
            assert claim["part"] in statement["said"]
            assert statement["about_inputs"] == sorted({
                verdict["piece"] for verdict in claim["verdicts"] if verdict["verdict"] == "supports"
            })
        assert decision["request"]["statements"] == expected
    assert [len(saved["absence_claims"]) for saved in ATTEMPTS] == [18, 11, 10, 6]
    print("Test passed!")


def test_each_input_of_the_answer_says_how_its_source_was_read(modules):
    print("Testing how each input was read...")
    first = {item["input"]: item for item in _replay()[0]["gap"]["answer_inputs"]}
    assert {name: item["reading"] for name, item in first.items()} == {
        "complaint_records": "whole", "deviation_records": "whole", "site_document_findings": "whole",
        "fda_manual_sources": "returned_excerpts",
    }
    assert first["site_document_findings"] == {
        "input": "site_document_findings", "step_id": "analyze_site_documents", "capability_id": "document_analyze",
        "output": "findings", "reading": "whole", "coverage": {"completed": 3, "expected": 3, "unit": "work_units"},
        "statements_about_it": 6,
    }
    # 13 of the first answer's 18 statements are about files read whole, 4 about one web search.
    whole = sum(item["statements_about_it"] for item in first.values() if item["reading"] == "whole")
    assert (whole, first["fda_manual_sources"]["statements_about_it"]) == (13, 4)
    print("Test passed!")


def test_the_second_and_third_decisions_hold_the_rounds_before_them(modules):
    print("Testing the earlier rounds of the saved turn...")
    decisions = _replay()
    assert "earlier_rounds" not in decisions[0]["gap"]

    def shown(decision):
        return [
            (item["round"], [(step["step_id"], step["capability_id"], step["sources_returned"], step["new_to_the_turn"])
                             for step in item["gather_steps"]], item["gaps_after"])
            for item in decision["gap"]["earlier_rounds"]
        ]

    still_open = [{"id": "i1", "outcome": "open"}]
    rounds = [
        (1, [("verify_fda_iom_references", "web_search", 4, 2)], still_open),
        (2, [("locate_precise_fda_iom_sections", "web_search", 4, 1)], still_open),
        (3, [("search_official_iom_inspection_guidance", "web_search", 2, 1)], still_open),
    ]
    for position in (1, 2, 3):
        assert shown(decisions[position]) == rounds[:position]
    # What the answer said was not found before and after each round, by the step that shows it.
    for item, before, after in zip(decisions[3]["gap"]["earlier_rounds"], BY_STEP, BY_STEP[1:]):
        assert (item["statements_before"], item["statements_after"]) == (before, after)
    # What each attempt recorded is what run 25 saved, and so is what asks the planner again.
    for saved, decision in zip(ATTEMPTS, decisions):
        assert decision["report"].get("gap_closure") == saved["gap_closure"]
        if saved["saved_round"]:
            assert {name: decision["round"][name] for name in saved["saved_round"]} == saved["saved_round"]
    for earlier, saved in zip(ATTEMPTS, ATTEMPTS[1:]):
        assert loop.returned_new_evidence(earlier["saved_round"], _gathered(saved, earlier["saved_round"])) is True
    print("Test passed!")


def test_a_reading_is_the_producers_own_check_and_never_a_default():
    print("Testing how a result says its source was read...")
    read = lambda status, *checks: loop.input_reading({"status": status, "checks": list(checks)})
    assert read("complete", "native_checkpoint_coverage") == "whole"
    assert read("complete", "complete_authorized_tables", "exact_row_lineage") == "whole"
    assert read("complete", "assigned_source_coverage:passed") == "whole"
    assert read("partial", "assigned_source_coverage:incomplete") == "partial"
    assert read("complete", "retained_adapter_output") == read("partial", "lossless_search_response") == "returned_excerpts"
    # An analysis whose sources were not all read, a composed answer and a result that says
    # nothing of a source are not called whole.
    assert read("complete", "assigned_source_coverage:incomplete") is None
    assert read("complete", "markdown_contract") is None and loop.input_reading(None) is None
    # Each check named here is one a producer of the application writes.
    sources = "".join(
        path.read_text(encoding="utf-8") for path in Path(str(APP_ROOT)).glob("functions_*.py")
        if path.name != "functions_gap_loop.py"
    )
    for check in loop.WHOLE_READ_CHECKS | loop.RETURNED_CHECKS:
        name = check.partition(":")[0]
        assert f"'{name}'" in sources or f'"{name}"' in sources, name
    print("Test passed!")


def test_a_long_list_is_cut_and_its_counts_are_not(modules):
    print("Testing more statements than are listed...")
    successor = importlib.import_module("functions_orchestration_plan_successor")
    saved = deepcopy(ATTEMPTS[0])
    count = successor.GAP_STATEMENTS_SHOWN + 1
    saved["absence_claims"] = [
        {"part": f"u{number}", "addresses": ["i1"], "verdicts": [{"verdict": "supports", "piece": "complaint_records"}]}
        for number in range(1, count + 1)
    ]
    # One statement two items ask for is one statement.
    saved["claim_items"].append({"id": "i2", "request_parts": ["r1"], "deliverables": []})
    saved["absence_claims"][0]["addresses"] = ["i1", "i2"]
    gaps = _gaps(saved)
    assert len(gaps) == 2 and len(loop.gap_statements(gaps)) == count
    gap = successor.PlanRevision(
        {"plan": {"steps": saved["steps"]}, "attempt_index": 1, "seeds": {}}, saved["rows"], set(),
        gap={"step_id": saved["answer_step_id"], "gaps": gaps, "gathered": {}},
    ).context()["gap"]
    first = gap["the_answer_met_these_only_by_stating_what_was_not_found"][0]
    assert (first["statement_count"], len(first["statements"]), first["statements_not_all_listed"]) == (count, count - 1, True)
    assert {item["input"]: item["statements_about_it"] for item in gap["answer_inputs"]}["complaint_records"] == count
    print("Test passed!")


def test_an_input_from_an_earlier_turn_says_only_that(modules):
    print("Testing an input an earlier turn made...")
    successor = importlib.import_module("functions_orchestration_plan_successor")
    saved = deepcopy(ATTEMPTS[0])
    _answer(saved)["inputs"]["complaint_records"]["binding"] = {
        "step_id": None, "output_name": None, "existing_result": {"alias": "earlier_1"},
    }
    gap = successor.PlanRevision(
        {"plan": {"steps": saved["steps"]}, "attempt_index": 1, "seeds": {}}, saved["rows"], set(),
        gap={"step_id": saved["answer_step_id"], "gaps": _gaps(saved), "gathered": {}},
    ).context()["gap"]
    shown = {item["input"]: item for item in gap["answer_inputs"]}["complaint_records"]
    assert shown == {"input": "complaint_records", "made_by_an_earlier_turn": True, "statements_about_it": 4}
    print("Test passed!")


def test_the_statements_are_kept_on_the_answers_report():
    print("Testing the saved report...")
    requirements = _requirements(ATTEMPTS[0])
    [stated] = [item for item in requirements if item.get("met_by") == "stated_gap"]
    assert len(stated["gap_statements"]) == 18
    assert all(set(item) == {"item", "part", "said", "pieces"} for item in stated["gap_statements"])
    assert all("gap_statements" not in item for item in requirements if item is not stated)
    # A check saved before this version has none, and its gaps are given as they were.
    earlier = {"status": "complete", "requirements": [
        {name: value for name, value in stated.items() if name != "gap_statements"},
    ]}
    assert "gap_statements" not in completeness.stated_gap_requirements(earlier)[0]
    print("Test passed!")


def test_the_route_gives_the_planner_the_rounds_and_saves_them_with_the_next(modules, monkeypatch):
    print("Testing the route's second decision...")
    earlier = loop.gap_round_facts(1, ["look"], GAPS, {"read_plan": GATHERED["read_plan"]}, statements={"read_plan": 2})
    closure = [{"id": "forecast", "outcome": "open"}]
    _decision, saved, _entries, extra, [revision] = _decide(
        modules.route, monkeypatch, {"kind": "plan", "document": NEW_READ},
        facts={"round": 2, "earlier": earlier, "closure": closure, "statements": {"look": 1, "not_attributed": 1}},
    )
    expected = [{
        "round": 1, "gather_steps": [{"step_id": "look", "sources": 2, "new_sources": 2}], "gaps_after": closure,
        "statements_before": {"read_plan": 2}, "statements_after": {"look": 1, "not_attributed": 1},
    }]
    assert revision.gap["rounds"] == expected
    gap = saved[0]["plan_revision"]["gap"]
    assert (gap["round"], gap["rounds"], gap["statements"]) == (2, expected, {"look": 1, "not_attributed": 1})
    assert (extra["earlier_round_count"], extra["gap_statement_count"], extra["gap_statement_not_attributed_count"]) == (1, 0, 1)
    print("Test passed!")


def test_the_planner_is_told_what_each_new_field_holds(modules):
    print("Testing the planner's description of the gap...")
    planner = importlib.import_module("functions_orchestration_planner")
    for name in ("statements", "about_inputs", "answer_inputs", "earlier_rounds", "gaps_after", *loop.INPUT_READINGS):
        assert name in planner.GAP_REVISION_INSTRUCTIONS
    print("Test passed!")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
