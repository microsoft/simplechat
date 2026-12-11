#!/usr/bin/env python3
# test_orchestration_continuation_labels.py
"""
Functional test for the continuation labels of the claim-by-claim answer check.
Version: 1.0.132
Implemented in: 1.0.129

This test ensures that the lines after a list item's line are numbered in that item's block,
that the labels' response format lets only a unit within its block be a continuation, that a
labeling reply which calls a unit that begins its block a continuation is refused with every
such unit named (its id, the unit before it and both blocks) as typed data, that the repair
call is given those units, and that one repair of the run 20 TRIB-11 shape (a table whose cell
holds a code span with a pipe, so the server and the renderer divide it into more cells than
the header has) finishes the check.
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

# The TRIB-11 shape: a heading, a table whose fourth row holds code spans with pipes, and a list.
TABLE_ANSWER = (
    "**Overall recommendation: HOLD.** The deck is an internal review copy.\n\n"
    "## Document properties\n\n"
    "| Priority | Property | Decision | Recommendation |\n"
    "|---|---|---|---|\n"
    "| 1 | **Keywords:** `DRAFT; RELEASE-PENDING` | Confirm whether these values stay. | **HOLD** pending review. |\n"
    "| 2 | Slide 2 text: `Internal discussion | not released` and `Dataset 1.0 | Internal review copy` "
    "| Decide whether Slide 2 is excluded. | **HOLD** until the reviewer decides. |\n\n"
    "1. **Slide 2 image:** decide whether it is informative. **REVISE.**\n"
)
# The OAGT-07 shape: a list item whose formula follows a hard line break, indented.
LIST_ANSWER = (
    "The pass ran from 00:10 to 00:50 UTC.\n\n"
    "- **Drain rate:** 0.86 points per minute, calculated from the first and final samples:  \n"
    "  \\((79.0 - 49.0) / 35\\), rounded to 0.86 points per minute.\n"
    "- **Voltage:** 27.7 V at 00:10.\n\n"
    "All samples were acquired."
)
REQUEST = "Which metadata and slides need a decision before sharing?"
INSTRUCTION = {"instruction": "Write the decision brief.", "approved_request": REQUEST}
CONTRACT = {"knowledge_basis": "sources", "response_policy": "available_information"}
EVIDENCE = {"deck": "The deck is an internal review copy. Release is pending."}
ITEMS = [{"what": "The decisions needed before sharing", "request_parts": ["r1"]}]


def _units(answer):
    return claims.number_answer(answer)[0]


def _spilled(answer):
    """The units the server numbers beyond the header's columns in the TRIB-11 row."""
    return [
        unit for unit in _units(answer)
        if unit.get("where", {}).get("row") == "2" and "column" not in unit.get("where", {})
    ]


class Labeler:
    """A labeling model that reads each unit as a statement, and the spilled cells of a row
    as the rest of the cell before, as the run 20 labeler did, until a problem names them."""

    def __init__(self, answer, *, continued):
        self.units = {unit["id"]: unit for unit in _units(answer)}
        self.continued = set(continued)
        self.problems = []
        self.formats = []

    def __call__(self, messages, stage, *, response_format=None):
        payload = json.loads(messages[-1]["content"])
        if stage == "completeness_claim_items":
            return json.dumps({"items": [{**item, "deliverables": [], "delivered": []} for item in ITEMS]})
        if stage == "completeness_claim_labels":
            self.formats.append(response_format)
            problem = payload.get("problem")
            self.problems.append(problem)
            named = {entry["unit"] for entry in (problem or {}).get("units", ())}
            labels = {}
            for unit_id in payload["label"]:
                unit = self.units[unit_id]
                role = "placed" if unit.get("placed") else "source"
                if unit_id in self.continued and unit_id not in named:
                    role = "continuation"
                labels[unit_id] = {"role": role, "addresses": ["i1"], "rests_on": []}
            return json.dumps({"labels": labels, "person_only": []})
        if stage == "completeness_claim_evidence":
            return json.dumps({"verdicts": {
                claim["id"]: {"verdict": "supports", "piece": "deck", "wording": ""} for claim in payload["claims"]
            }})
        if stage == "completeness_claim_conclusions":
            return json.dumps({"conclusions": {
                item["id"]: {"follows": True, "reason": ""} for item in payload["conclusions"]
            }})
        raise AssertionError(f"Unexpected stage {stage}")


def _assess(answer, model, **options):
    return claims.assess_claims(
        answer, instruction=INSTRUCTION, contract=CONTRACT, evidence=EVIDENCE, invoke=model, **options,
    )


def test_list_item_lines_share_the_item_block():
    """A formula on the line after a list item's line is the rest of that item."""
    print("Testing that a list item's later lines are in its block...")
    units = _units(LIST_ANSWER)
    by_text = {unit["text"].split()[0]: unit for unit in units}
    rate, formula = by_text["**Drain"], by_text["\\((79.0"]
    assert formula["block"] == rate["block"]
    assert by_text["**Voltage:**"]["block"] == rate["block"] + 1
    previous = {unit["id"]: before for before, unit in zip([None, *units], units)}
    assert claims.continues(formula, previous[formula["id"]])
    # A labeling reply that joins the formula to its item is used, as one claim.
    model = Labeler(LIST_ANSWER, continued=[formula["id"]])
    _requirements, record = _assess(LIST_ANSWER, model)
    joined = next(claim for claim in record["claims"] if claim["id"] == rate["id"])
    assert joined["units"] == [rate["id"], formula["id"]]
    assert record["counts"]["continuation_count"] == 1
    # The empty-structure check reads the item's later lines as its content.
    assert not claims.empty_structures("- **Rate:**  \n  0.86 per minute.")
    print("Test passed!")


def test_label_format_offers_continuation_only_within_a_block():
    """A unit that begins its paragraph, item, heading or cell is not offered continuation."""
    print("Testing the labels' response format...")
    units = _units(TABLE_ANSWER)
    previous = {unit["id"]: before for before, unit in zip([None, *units], units)}
    schema = claims.labels_response_format(units, ["i1"], previous)["json_schema"]["schema"]
    refs = schema["properties"]["labels"]["properties"]
    assert "continuation" in schema["$defs"]["label"]["properties"]["role"]["enum"]
    assert "continuation" not in schema["$defs"]["opening"]["properties"]["role"]["enum"]
    for unit in units:
        expected = "label" if claims.continues(unit, previous[unit["id"]]) else "opening"
        assert refs[unit["id"]]["$ref"] == f"#/$defs/{expected}", unit["id"]
    # Every cell the code-span pipes made begins a block of its own.
    spilled = _spilled(TABLE_ANSWER)
    assert len(spilled) >= 2
    assert all(refs[unit["id"]]["$ref"] == "#/$defs/opening" for unit in spilled)
    # Without the units before them, every unit begins a block, as before a call knew them.
    bare = claims.labels_response_format(units, ["i1"])["json_schema"]["schema"]
    assert {ref["$ref"] for ref in bare["properties"]["labels"]["properties"].values()} == {"#/$defs/opening"}
    print("Test passed!")


def test_trib11_shape_names_the_units_and_one_repair_finishes():
    """The refusal names every offending unit, and one repair given them finishes the check."""
    print("Testing the TRIB-11 shape and its repair...")
    units = _units(TABLE_ANSWER)
    by_id = {unit["id"]: unit for unit in units}
    previous = {unit["id"]: before for before, unit in zip([None, *units], units)}
    spilled = [unit["id"] for unit in _spilled(TABLE_ANSWER)]
    heading = next(unit["id"] for unit in units if unit["text"] == "Document properties")
    model = Labeler(TABLE_ANSWER, continued=[*spilled, heading])
    saved = {}

    def keep(record):
        saved["record"] = record

    with pytest.raises(claims.ClaimCheckError) as refused:
        _assess(TABLE_ANSWER, model, save=keep)
    details = refused.value.details
    assert refused.value.code == "completeness_report_invalid"
    assert details["reply_rule"] == "continuation_invalid"
    assert details["continuation_unit_count"] == len(spilled) + 1
    named = {entry["unit"]: entry for entry in details["units"]}
    assert set(named) == {*spilled, heading}
    for unit_id, entry in named.items():
        before = previous[unit_id]
        assert entry == {
            "unit": unit_id, "block": by_id[unit_id]["block"], "before": before["id"],
            "before_block": before["block"], "before_placed": False,
        }
        assert entry["block"] != entry["before_block"]
    # The repair: the engine passes the refusal back as the problem of the next check.
    problem = {"code": str(refused.value), **details}
    told = claims.reply_problem(problem)
    assert told["rule"] == "continuation_invalid" and told["units"] == details["units"]
    _requirements, record = _assess(TABLE_ANSWER, model, saved=saved["record"], problem=problem)
    assert model.problems[-1]["units"] == details["units"]
    # The labeling call refused is the one made again, once, and the repair finishes the check.
    assert len(model.problems) == 2 and model.problems[0] is None
    assert record["counts"]["continuation_count"] == 0
    assert record["counts"]["unit_count"] == len(units)
    print("Test passed!")


def test_a_unit_without_a_unit_before_is_named_with_an_empty_before():
    """The answer's first unit labeled a continuation is named with no unit before it."""
    print("Testing a continuation with no unit before it...")
    first = _units(LIST_ANSWER)[0]["id"]
    with pytest.raises(claims.ClaimCheckError) as refused:
        _assess(LIST_ANSWER, Labeler(LIST_ANSWER, continued=[first]))
    assert refused.value.details["units"] == [
        {"unit": first, "block": 1, "before": "", "before_block": 0, "before_placed": False},
    ]
    print("Test passed!")


def test_refusal_count_reaches_the_diagnostic():
    """The count of offending units is a closed diagnostic field; the units are not logged."""
    print("Testing the diagnostic of a refused continuation...")
    with open(os.path.join(str(APP_ROOT), "functions_task_completeness.py"), encoding="utf-8") as handle:
        source = handle.read()
    assert '"continuation_unit_count",' in source
    assert claims.CLAIM_CHECK_VERSION >= 7
    print("Test passed!")


def _run_all():
    """Run every test for the __main__ runner: True when all pass."""
    for test in (
        test_list_item_lines_share_the_item_block,
        test_label_format_offers_continuation_only_within_a_block,
        test_trib11_shape_names_the_units_and_one_repair_finishes,
        test_a_unit_without_a_unit_before_is_named_with_an_empty_before,
        test_refusal_count_reaches_the_diagnostic,
    ):
        try:
            test()
        except Exception as error:
            print(f"Test failed: {error}")
            import traceback
            traceback.print_exc()
            return False
    return True


if __name__ == "__main__":
    sys.exit(0 if _run_all() else 1)
