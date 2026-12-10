#!/usr/bin/env python3
# test_orchestration_run21_calculations.py
"""
Functional test for run 21 class 6: calculations (TRE-14 and TRE-09).
Version: 1.0.161
Implemented in: 1.0.161

This test ensures that the three faults found in run 21's saved turn ledgers are answered,
and replays the real saved data of both cases (fixtures/orchestration_run21_calculation_cases.json,
document IDs replaced, every program part as it was saved):

- A finding its author has been given, or one that names a rule and holds nothing to act on,
  goes back with a closer look at the place it names, instead of ending the step. TRE-14 t1's
  first attempt ended on its fourth call: its program left two fields of a project step
  without a value by a null expression, which was read as a field a model writes and
  returned as relational_expression_invalid with a step number and nothing else. That
  expression now holds no value, and the check that remains names its fields.
- A rule statement never costs a result. TRE-14 t1's second attempt ran a program that stated
  its rule four times; each time its author answered the result with that rule, and the step
  ended with nothing published. The reply now keeps the result. A rule stands only for an
  author that holds no program: the third attempt's statement stood under another name while
  a program with findings to correct was in hand.
- A figure an earlier question published keeps its value under its name. TRE-09's second turn
  was given the first turn's program, copied its steps and changed the filter that selects
  the baseline, because its question named another column: 23 postings and $18,392.02 where
  the first turn had published 21 and $17,292.02.

The loop itself (the author asked again, the result kept, the finding returned) is exercised
in test_orchestration_relational_results.py: mutations correction_exhausted,
evaluation_exhausted, repeat_then_corrected, null_expression, rule_restated_at_review,
rule_at_review_then_accepted, rule_other_name_with_program, rule_repeated_unchanged and
established_figure_changed.
"""

from copy import deepcopy
from decimal import Decimal
import hashlib
import importlib
import json
import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from functions_orchestration_turn_ledger import TurnLedger, finding_has_detail  # noqa: E402
from functions_tabular_relational import (  # noqa: E402
    ESTABLISHED_FIGURE_CHANGED, TabularRelationalError, normalize_relational_spec,
    relational_closer_look, relational_established_figure_changes, relational_program_findings,
    relational_result_figures,
)
from functions_tabular_transformations import (  # noqa: E402
    evaluate_tabular_transformation_row, get_tabular_transformation_model_fields,
)
from test_tabular_relational_calculations import join_spec, run  # noqa: E402

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "orchestration_run21_calculation_cases.json")
with open(FIXTURE, encoding="utf-8") as handle:
    CASES = json.load(handle)
TRE14 = CASES["tre14_turn_1"]
TRE09 = CASES["tre09"]


def _native():
    return importlib.import_module("functions_orchestration_native_results")


def _relational():
    return importlib.import_module("functions_tabular_relational")


def _sha(value):
    return hashlib.sha256(json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()


def test_the_fixture_holds_the_program_parts_as_they_were_saved():
    """Each part's digest was computed where the ledgers were read, before any ID was replaced."""
    first, second = TRE14["attempt_1"], TRE14["attempt_2"]
    assert _sha(first["step_5"]) == first["sha256"]["step_5"]
    assert _sha(first["step_9"]) == first["sha256"]["step_9"]
    assert _sha(second["output"]) == second["sha256"]["output"]
    assert _sha(second["rules_not_defined"]) == second["sha256"]["rules_not_defined"]
    for name in ("turn_1_baseline_steps", "turn_2_baseline_steps", "baseline_output_fields"):
        assert _sha(TRE09[name]) == TRE09["sha256"][name]
    # No document, conversation, run or user identifier of the run is in it.
    text = json.dumps(CASES)
    assert "run_" not in text and "@" not in text
    assert {item["document_id"] for item in TRE14["datasets"]} == {f"doc-{number:02d}" for number in range(1, 11)}


# --- TRE-14 t1, attempt 1: the finding that named a rule and nothing else ------------------------

def test_the_finding_that_ended_the_first_attempt_held_nothing_to_act_on():
    """What the saved ledger shows: four findings of one check, none with detail, the last a repeat."""
    attempt = TRE14["attempt_1"]
    assert [entry[:4] for entry in attempt["ledger"]] == [
        ["finding", "relational_expression_invalid", "transform", "asked_again"],
    ] * 3 + [["finding", "relational_expression_invalid", "transform", "repeated"]]
    assert all(entry[4] == {"detail": False} for entry in attempt["ledger"])
    assert finding_has_detail(attempt["last_finding"]) is False
    # It named step 9 of 39, a project step, and nothing in it.
    assert attempt["program_outline"][attempt["last_finding"]["step_index"]] == [
        "out_invoice", "project", "invoice_only",
    ]
    assert len(attempt["program_outline"]) == 39
    # The step wrote two fields with a null expression. The shared grammar, which that step's
    # transform was read by, takes a field with no mode and no expression as one a model writes.
    step = attempt["step_9"]
    without = [field["name"] for field in step["transform"]["fields"] if field["expression"] is None]
    assert without == ["amount_usd", "absolute_exposure"]
    assert get_tabular_transformation_model_fields(step["transform"]) == without
    # Its neighbour, step 5, wrote no such field and was never the finding's step.
    assert get_tabular_transformation_model_fields(attempt["step_5"]["transform"]) == []


def test_the_saved_step_is_now_read_as_fields_that_hold_no_value():
    relational = _relational()
    step = TRE14["attempt_1"]["step_9"]
    normalized = relational._precise_spec(step["transform"], check="transform", step_index=9, step_op="project")
    fields = {field["name"]: field for field in normalized["fields"]}
    assert all(field["mode"] == "deterministic" for field in fields.values())
    assert fields["amount_usd"]["expression"] is None and fields["absolute_exposure"]["expression"] is None
    assert get_tabular_transformation_model_fields(normalized) == []
    row = {
        "invoice_eval.category": "INVOICE_NOT_LINKED", "invoices.invoice_line_id": "IL-1",
        "invoices.invoice_ref": "INV-1", "purchase_orders.program": "OPS", "invoices.vendor_ref": "V-1",
        "invoice_eval.gap": "No purchase order line.",
    }
    record = evaluate_tabular_transformation_row(normalized, row, empty_is_no_value=True)
    assert record["amount_usd"] is None and record["absolute_exposure"] is None
    assert (record["category"], record["severity"]) == ("INVOICE_NOT_LINKED", "MEDIUM")
    # The program is not rewritten: the step stays as its author wrote it.
    assert step["transform"]["fields"][5] == {
        "expression": None, "name": "amount_usd", "nullable": True, "type": "number",
    }


def _program_around(step):
    """A small program that ends in the saved step: what it reads is built from two tables."""
    return {
        "version": "tabular-relate-v1",
        "datasets": [
            {"alias": "invoices", "document_id": "doc-05"}, {"alias": "purchase_orders", "document_id": "doc-01"},
        ],
        "steps": [{
            "id": "invoice_po", "op": "join", "left": "invoices", "right": "purchase_orders",
            "how": "left", "cardinality": "many_to_one",
            "on": [{"left": "invoices.po_line_id", "right": "purchase_orders.po_line_id"}],
        }, {
            "id": "invoice_eval", "op": "derive", "input": "invoice_po",
            "transform": {"version": "tabular-transform-v2", "fields": [
                {"name": "category", "type": "string", "expression": {"op": "case", "branches": [{
                    "when": {"op": "is_null", "value": {"source": "purchase_orders.program"}},
                    "then": "INVOICE_NOT_LINKED",
                }], "else": "INVOICE_LINKED"}},
                {"name": "gap", "type": "string", "nullable": True, "expression": {"value": None}},
            ]},
        }, {
            "id": "invoice_only", "op": "filter", "input": "invoice_eval",
            "predicate": {"op": "eq", "left": {"source": "invoice_eval.category"}, "right": {"value": "INVOICE_NOT_LINKED"}},
        }, deepcopy(step)],
        "result": step["id"],
        "output": {"version": "tabular-transform-v2", "fields": [
            {"name": "category", "type": "string", "expression": {"source": "out_invoice.category"}},
            {"name": "primary_id", "type": "string", "expression": {"source": "out_invoice.primary_id"}},
            {"name": "amount_usd", "type": "number", "nullable": True, "expression": {"source": "out_invoice.amount_usd"}},
            {"name": "severity", "type": "string", "expression": {"source": "out_invoice.severity"}},
        ]},
    }


def test_a_program_with_the_saved_step_passes_both_checks_and_runs():
    """Before, this program was returned on every call for the saved step and never ran."""
    program = _program_around(TRE14["attempt_1"]["step_9"])
    headers = {
        "invoices": ["invoice_line_id", "invoice_ref", "po_line_id", "vendor_ref"],
        "purchase_orders": ["po_line_id", "program"],
    }
    assert relational_program_findings(deepcopy(program), ["doc-05", "doc-01"], headers) == []
    result = run(program, {
        "doc-05": b"invoice_line_id,invoice_ref,po_line_id,vendor_ref\nIL-1,INV-1,PO-9,V-1\nIL-2,INV-2,PO-1,V-2\n",
        "doc-01": b"po_line_id,program\nPO-1,OPS\n",
    })
    assert result["records"] == [
        {"category": "INVOICE_NOT_LINKED", "primary_id": "IL-1", "amount_usd": None, "severity": "MEDIUM"},
    ]
    # The step is in the program the result's coverage keeps, as written.
    assert result["coverage"]["operation_spec"]["steps"][3] == TRE14["attempt_1"]["step_9"]


def test_the_check_that_remains_names_its_fields():
    """A field with no expression at all is the schema's finding; the check behind it says which."""
    relational = _relational()
    transform = deepcopy(TRE14["attempt_1"]["step_9"]["transform"])
    del transform["fields"][5]["expression"]
    with pytest.raises(TabularRelationalError) as error:
        relational._precise_spec(transform, check="transform", step_index=9, step_op="project")
    assert error.value.code == "relational_expression_invalid"
    assert error.value.detail == {"check": "transform", "step_index": 9, "step_op": "project"}
    feedback = error.value.feedback
    assert feedback["fields_left_to_a_model"] == ["amount_usd"]
    assert feedback["expression_for_no_value"] == {"value": None}
    assert feedback["rule_broken"] == relational.NOT_DETERMINISTIC_RULE and feedback["part"] == "transform"
    assert finding_has_detail(_native()._safe_program_correction(error.value)) is True
    # In a whole program the schema says so first, by the field's own path.
    program = _program_around(TRE14["attempt_1"]["step_9"])
    del program["steps"][3]["transform"]["fields"][5]["expression"]
    (finding,) = relational_program_findings(program, ["doc-05", "doc-01"])
    assert (finding.code, finding.detail["check"]) == ("relational_spec_invalid", "schema")
    assert finding.feedback["schema_problems"][0]["missing_properties"] == ["expression"]


def _saved_program_shape(attempt):
    """A program of the saved outline, with the two saved steps in their places."""
    steps = [{"id": name, "op": operation} for name, operation, _inputs in attempt["program_outline"]]
    steps[5], steps[9] = deepcopy(attempt["step_5"]), deepcopy(attempt["step_9"])
    return {"version": "tabular-relate-v2", "datasets": deepcopy(TRE14["datasets"]), "steps": steps,
            "result": attempt["result"]}


def test_the_recorded_finding_goes_back_with_the_step_it_names():
    """The same finding, entered again as the saved ledger has it, now shows its place."""
    native = _native()
    attempt = TRE14["attempt_1"]
    program = _saved_program_shape(attempt)
    finding = deepcopy(attempt["last_finding"])
    look = native._closer_look(program, finding, again=True, before=program)
    assert (look["part"], look["step"], look["step_index"]) == ("step", "out_invoice", 9)
    assert look["as_written"] == attempt["step_9"]
    assert look["contract"]["operation"] == "project" and look["contract"]["required"] == ["input", "transform"]
    fields = look["contract"]["parameters"]["transform"]["properties"]["fields"]["items"]
    assert fields["required"] == ["name", "type", "expression"]
    assert look["given_before"] is True and look["part_changed_since_last_given"] is False
    # With it the finding holds something to act on, and is another finding than without it.
    given = {**finding, "feedback": {native.CLOSER_LOOK: look}}
    assert finding_has_detail(given) is True
    assert native._finding_identity(given) != native._finding_identity(finding)
    # The same part returned again gives the same closer look: that, and nothing less, is a
    # finding its author has been given, and ends the step.
    again = native._closer_look(deepcopy(program), finding, again=True, before=deepcopy(program))
    assert native._finding_identity({**finding, "feedback": {native.CLOSER_LOOK: again}}) == native._finding_identity(given)
    # A part that changed is new to its author, whatever the finding.
    changed = deepcopy(program)
    changed["steps"][9]["transform"]["fields"][5]["expression"] = ""
    other = native._closer_look(changed, finding, again=True, before=program)
    assert other["part_changed_since_last_given"] is True
    assert native._finding_identity({**finding, "feedback": {native.CLOSER_LOOK: other}}) != native._finding_identity(given)


def test_what_is_kept_of_a_closer_look_is_which_part_it_showed():
    native = _native()
    attempt = TRE14["attempt_1"]
    program = _saved_program_shape(attempt)
    finding = deepcopy(attempt["last_finding"])
    told = [native._told(finding)]
    # The finding as the author was told it the first time is recognised with a closer look.
    assert native._given_before(told, finding) is True
    look = native._closer_look(program, finding, again=True, before=program)
    given = {**finding, "feedback": {native.CLOSER_LOOK: look}, "program": program}
    kept = native._told(given)
    assert kept["feedback"] == {native.CLOSER_LOOK: {
        "part": "step", "step": "out_invoice", "step_index": 9, "given_before": True,
        "part_changed_since_last_given": False,
    }}
    assert "program" not in kept and len(json.dumps(kept)) < 400
    assert native._given_before([kept], finding) is True
    # A finding of another check, or at another role, was not given.
    assert native._given_before([kept], {**finding, "check": "predicate"}) is False
    # The step's saved state admits it: a finding's feedback is the only place it lives.
    assert set(kept) == {"category", "check", "location", "feedback"}


def test_a_closer_look_shows_what_a_program_holds_where_it_departs_from_its_schema():
    """FDA-06 t1: a program with a step that was no object, and no result or output, twice."""
    program = join_spec()
    program["steps"].append("},{")
    del program["result"], program["output"]
    (finding,) = relational_program_findings(program, ["sales", "catalog"])
    assert finding.detail["check"] == "schema" and finding.detail["schema_problem_count"] == 3
    look = relational_closer_look(program, check="schema", step_index=0, location=finding.detail)
    assert look["part"] == "schema" and look["schema_problem_count"] == 3
    whole, step = look["problems"][0], look["problems"][1]
    # The program as a whole: the properties it holds. Its author has the program.
    assert whole == {
        "path": [], "keyword": "required", "written_type": "object",
        "properties_written": ["datasets", "steps", "version"],
    }
    # The step: what was written there.
    assert step == {"path": ["steps", 2], "keyword": "type", "written_type": "string", "as_written": "},{"}
    # Other places: the output, the stated rules, and a finding with no place in the program.
    assert relational_closer_look(join_spec(), check="output", location={})["part"] == "output"
    rules = relational_closer_look({**join_spec(), "rules_not_defined": []}, check="rule_fields", location={"value_index": 0})
    assert rules["part"] == "rules_not_defined" and rules["output_fields_written"] == ["code", "amount"]
    outline = relational_closer_look(join_spec(), check="result_sources", location={"missing_count": 1})
    assert outline == {
        "part": "program", "properties_written": ["datasets", "output", "result", "steps", "version"],
        "steps_written": [["matched", "join"], ["priced", "derive"]], "result": "priced",
    }
    assert relational_closer_look("not a program", check="schema") is None
    # A part too long to show whole says so and names what it holds.
    relational = _relational()
    long_step = {"id": "wide", "op": "derive", "input": "matched", "transform": {
        "version": "tabular-transform-v2",
        "fields": [{"name": f"field_{number}", "type": "string", "expression": "x" * 200} for number in range(40)],
    }}
    wide = relational_closer_look(
        {**join_spec(), "steps": [long_step]}, check="transform", step_index=0,
        location={"step_op": "derive", "field_index": 3},
    )
    assert wide["as_written_not_shown"] == relational.CLOSER_LOOK_NOT_SHOWN and "as_written" not in wide
    assert wide["properties_written"] == ["id", "input", "op", "transform"]
    assert wide["field_as_written"]["name"] == "field_3"


def test_a_row_the_data_refused_keeps_how_its_columns_read_for_the_closer_look():
    program = join_spec()
    amount = program["steps"][1]["transform"]["fields"][0]
    amount["expression"] = {
        "op": "case", "else": deepcopy(amount["expression"]),
        "branches": [{"when": {"op": "gt", "left": {"source": "sales.quantity"}, "right": {"value": 1}},
                      "then": deepcopy(amount["expression"])}],
    }
    sources = {"sales": b"code,quantity\n007,3\n008,\n009,2\n", "catalog": b"sku,price\n008,0.20\n007,0.10\n009,x\n"}
    with pytest.raises(Exception) as error:
        run(program, sources)
    # The finding itself is as it was: which field, and what it reads.
    assert error.value.feedback["columns_the_field_reads"] == ["catalog.price", "sales.quantity"]
    assert "closer_look" not in error.value.feedback
    assert error.value.closer_look == {
        "rows_in_the_input": 3,
        "how_each_column_the_field_reads_is_read": [
            {"column": "catalog.price", "reads_as": "mixed", "cells": {"numeric_text": 2, "text": 1}},
            {"column": "sales.quantity", "reads_as": "number", "cells": {"blank": 1, "numeric_text": 2}},
        ],
    }
    native = _native()
    correction = native._safe_program_correction(error.value)
    look = native._closer_look(program, correction, error.value, again=True, before=program)
    assert look["how_each_column_the_field_reads_is_read"] == error.value.closer_look[
        "how_each_column_the_field_reads_is_read"
    ]
    assert (look["step"], look["field_as_written"]["name"]) == ("priced", "amount")
    # Counts and the author's own names: no cell of either table.
    assert "0.20" not in json.dumps(look) and '"x"' not in json.dumps(look)


def test_the_ledger_records_that_a_finding_went_back_with_a_closer_look():
    ledger = TurnLedger()
    exchange = ledger.exchange("step", "program_author", 24, run_id="run-1", step_id="calculate")
    exchange.call()
    finding = deepcopy(TRE14["attempt_1"]["last_finding"])
    assert exchange.finding(finding, code=finding["category"], rule=finding["check"]) == (True, True)
    exchange.call()
    look = {**finding, "feedback": {"closer_look": {"part": "step", "given_before": True}}}
    assert exchange.finding(look, code=finding["category"], rule=finding["check"], closer_look=True) == (True, True)
    exchange.call()
    # The same closer look again is what ends the exchange.
    assert exchange.finding(look, code=finding["category"], rule=finding["check"], closer_look=True) == (False, False)
    told = ledger.entries(kind="finding")
    assert [entry.get("closer_look") for entry in told] == [None, True, True]
    assert [entry["outcome"] for entry in told] == ["asked_again", "asked_again", "repeated"]
    assert [entry["detail"] for entry in told] == [False, True, True]
    summary = ledger.summary()
    assert (summary["closer_look_count"], summary["repeated_finding_count"]) == (2, 1)
    assert summary["finding_without_detail_count"] == 1


# --- TRE-14 t1, attempt 2: the result its author answered with a rule it had stated -------------

def _second_attempt_program():
    attempt = TRE14["attempt_2"]
    return {
        "version": "tabular-relate-v2", "datasets": deepcopy(TRE14["datasets"]),
        "steps": [{"id": name, "op": operation} for name, operation in attempt["program_outline"]],
        "result": attempt["result"], "output": deepcopy(attempt["output"]),
        "rules_not_defined": deepcopy(attempt["rules_not_defined"]),
    }


def test_the_second_attempt_lost_a_result_that_had_run_four_times():
    """What the saved ledger shows: four results read, and the step ended on a repeated refusal."""
    ledger = TRE14["attempt_2"]["ledger"]
    assert sum(1 for entry in ledger if entry[1:4] == ["result_review", "result_profile", "asked_again"]) == 4
    assert sum(1 for entry in ledger if entry[2] == "statement_rule_declarable") == 5
    assert ledger[-1][:4] == ["finding", "relational_statement_refuted", "statement_rule_declarable", "repeated"]
    assert TRE14["attempt_2"]["calls_used"] == 13 and TRE14["attempt_2"]["step_failure"] == "calculation_program_invalid"
    # The request asked for the largest exceptions; the step's question added a severity.
    assert "severity" not in TRE14["request"] and "severity/rank" in TRE14["calculation_question"]


def test_the_rule_stated_at_the_result_is_the_one_the_saved_program_states():
    native = _native()
    relational = _relational()
    program = _second_attempt_program()
    gap = relational.relational_rule_fields_gap(program)
    rule = TRE14["attempt_2"]["rules_not_defined"][0]["name"]
    # The program states the rule fully: the field it names is written and holds no value.
    assert gap["rules_not_defined"] == [rule] and gap["rule_fields_gap"] == []
    assert program["output"]["fields"][2] == {
        "expression": {"value": None}, "name": "severity", "nullable": True, "type": "string",
    }
    statements = TRE14["attempt_2"]["statements_made_at_the_result"]
    assert len(statements) == 4 and len({item["reason"] for item in statements}) == 3
    for statement in statements:
        # Each reply keeps the result now, whatever the words of its reason.
        assert native._rule_a_program_states({"cannot_be_written": statement}, program) == rule
    # Until 1.0.161 each was judged as a statement and refused as a rule a program can state,
    # with nothing about the program that already stated it: the result under review had no
    # finding to answer with. That refusal is what still meets a rule the program does not state.
    review = {"category": native.RESULT_REVIEW, "program": program}
    assert native._program_open_finding(review) is None and native._program_ran(review) is True
    other = {"cannot_be_written": {**statements[0], "name": "a rule the program does not state"}}
    assert native._rule_a_program_states(other, program) is None
    with pytest.raises(TabularRelationalError) as refused:
        native._judge_author_statement(other, {}, [], last_program=program, last_program_ran=True)
    assert refused.value.detail == {"check": "statement_rule_declarable"}
    assert refused.value.feedback["last_program_ran"] is True
    assert refused.value.feedback["last_program"]["rules_not_defined"] == [rule]


def test_a_refusal_is_the_same_one_whatever_reason_its_author_gave():
    """The reason is the author's own text. It made each of these refusals count as new."""
    native = _native()
    program = _second_attempt_program()
    refusals = []
    for statement in TRE14["attempt_2"]["statements_made_at_the_result"]:
        with pytest.raises(TabularRelationalError) as refused:
            native._judge_author_statement(
                {"cannot_be_written": statement}, {}, [], last_program=program, last_program_ran=True,
            )
        # As the loop keeps it: the author's reason is quoted back with the refusal.
        refused.value.feedback = {**refused.value.feedback, "author_reason": statement["reason"]}
        refusals.append(native._safe_program_correction(refused.value))
    assert len({item["feedback"]["author_reason"] for item in refusals}) == 3
    assert len({native._finding_identity(item) for item in refusals}) == 1
    # Told once, each later one is recognised as given, in any words.
    told = [native._told(refusals[0])]
    assert all(native._given_before(told, item) for item in refusals[1:])
    # What the server found still tells two refusals apart.
    other = deepcopy(refusals[0])
    other["feedback"]["rule"] = "another rule"
    assert native._finding_identity(other) != native._finding_identity(refusals[0])


# --- TRE-14 t1, attempt 3, and t3: when a rule statement stands ---------------------------------

def _third_attempt_program():
    described = TRE14["attempt_3"]["last_program_as_its_refusal_described_it"]
    return {
        "version": "tabular-relate-v2", "datasets": deepcopy(TRE14["datasets"]), "steps": [],
        "result": "ranked",
        "output": {"version": "tabular-transform-v2", "fields": [
            {"name": name, "type": "string", "nullable": True, "expression": {"value": None}}
            for name in described["fields_the_output_writes"]
        ]},
        "rules_not_defined": [{
            "name": described["rules_not_defined"][0], "reason": "No source defines it.",
            "fields": described["rule_fields_gap"][0]["fields_the_output_does_not_write"],
        }],
    }


def _contract_given(native, rule):
    """What the author holds once a rule was refused as one a program can state."""
    with pytest.raises(TabularRelationalError) as refused:
        native._judge_author_statement(
            {"cannot_be_written": {"missing": "rule", "name": rule, "reason": "No source defines it."}}, {}, [],
        )
    return [native._told(native._safe_program_correction(refused.value))]


def test_the_third_attempts_statement_does_not_stand_while_its_program_is_held():
    native = _native()
    relational = _relational()
    attempt = TRE14["attempt_3"]
    program = _third_attempt_program()
    # The program as its refusal described it, read back.
    described = relational.relational_rule_fields_gap(program)
    for name in ("fields_the_output_writes", "rule_fields_gap", "rules_not_defined", "written"):
        assert described[name] == attempt["last_program_as_its_refusal_described_it"][name]
    told = _contract_given(native, attempt["rule_first_stated"])
    statement = {"cannot_be_written": attempt["statement_that_stood"]}
    assert attempt["statement_that_stood"]["name"] != attempt["rule_first_stated"]
    assert attempt["ledger"][-1] == ["observation", "relational_not_expressible", "", "stated"]
    with pytest.raises(TabularRelationalError) as refused:
        native._judge_author_statement(
            statement, {}, told, last_program=program, last_finding=attempt["last_program_was_returned_for"],
        )
    feedback = refused.value.feedback
    assert refused.value.detail == {"check": "statement_rule_declarable"}
    # Another name, so not a rule made again; it is refused all the same, with the program.
    assert "statement_made_again" not in feedback and feedback["statement_stands_when_made_again"] is False
    assert feedback["last_program_states_this_rule"] is False
    assert feedback["last_program_finding"] == attempt["last_program_was_returned_for"]
    assert feedback["last_program"]["rule_fields_gap"] == attempt["last_program_as_its_refusal_described_it"]["rule_fields_gap"]
    # The step does not end as a rule the sources do not define.
    failure = native._failure({"step_id": "calculate"}, refused.value, "execution")["failure"]
    assert failure["calculation_cause"] == "calculation_program_invalid" and failure["calculation_revisable"] is True
    assert attempt["step_failure"] == "calculation_rule_undefined"


def test_an_author_with_no_program_is_taken_at_its_word_the_second_time():
    """TRE-14 t3: one rule, no program, ten calls. The second statement now ends the step."""
    native = _native()
    attempt = CASES["tre14_turn_3"]["attempt_1"]
    assert (attempt["calls_used"], attempt["refusals_of_that_rule"], attempt["program_written"]) == (10, 9, False)
    told = _contract_given(native, attempt["rule"])
    assert told[0]["feedback"]["statement_stands_when_made_again"] is True
    assert told[0]["feedback"]["last_program"] == {"written": False}
    for reason in attempt["first_three_reasons"]:
        stands = native._judge_author_statement(
            {"cannot_be_written": {"missing": "rule", "name": attempt["rule"], "reason": reason}}, {}, told,
        )
        assert stands == {"missing": "rule", "name": attempt["rule"]}
    standing = TabularRelationalError(
        native.PROGRAM_NOT_EXPRESSIBLE, detail={"check": "author_statement"},
        feedback={"author_reason": attempt["first_three_reasons"][1], **stands},
    )
    failure = native._failure({"step_id": "calculate"}, standing, "execution")["failure"]
    # Its own outcome, which no attempt repeats: the plan's author is given the statement.
    assert failure["calculation_cause"] == "calculation_rule_undefined"
    assert failure.get("calculation_revisable") is not True
    # A column of that name in the preparation still refutes it, as before.
    with pytest.raises(TabularRelationalError) as held:
        native._judge_author_statement(
            {"cannot_be_written": {"missing": "rule", "name": "source_rule", "reason": "x"}},
            {"ledger": ["source_rule"]}, told,
        )
    assert held.value.feedback["statement_stands_when_made_again"] is False


# --- TRE-09: a later turn keeps the figure an earlier turn published -----------------------------

def _ledger():
    """A ledger with the saved headers, in which the two turns' filters select 21 and 23 postings."""
    headers = TRE09["ledger_headers"]
    rows = []

    def posting(program, posting_date, period, status, amount):
        number = len(rows) + 1
        values = {
            "exercise": "synthetic", "reporting_period": period, "cutoff_utc": "2026-09-30T23:59:59Z",
            "evidence_as_of_utc": "2026-10-05T23:59:59Z", "source_rule": "posted_usd is the signed amount",
            "posting_id": f"P-{number:03d}", "transaction_id": f"T-{number:03d}", "program": program,
            "posting_date": posting_date, "status": status, "currency": "USD", "native_amount": amount,
            "posted_usd": amount, "invoice_ref": f"INV-{number:03d}", "vendor_ref": f"V-{number % 5:02d}",
            "vendor_name": f"Vendor {number % 5}", "description": "synthetic posting",
        }
        rows.append(",".join(values[name] for name in headers))

    # Posted in September by both the posting date and the reporting period: 21 postings.
    for day in range(1, 7):
        posting("OPS", f"2026-09-{day:02d}", "2026-09", "POSTED", "800.00")
    posting("OPS", "2026-09-07", "2026-09", "POSTED", "-200.00")
    posting("OPS", "2026-09-08", "2026-09", "POSTED", "2292.02")
    for day in range(9, 16):
        posting("CAP", f"2026-09-{day:02d}", "2026-09", "POSTED", "800.00")
    for day in range(16, 22):
        posting("RES", f"2026-09-{day:02d}", "2026-09", "POSTED", "800.00")
    # Reported in September, posted outside it: the two postings the second turn added.
    posting("OPS", "2026-08-31", "2026-09", "POSTED", "600.00")
    posting("CAP", "2026-10-01", "2026-09", "POSTED", "500.00")
    # Neither turn's baseline.
    posting("RES", "2026-08-15", "2026-08", "POSTED", "300.00")
    posting("OPS", "2026-09-10", "2026-09", "DRAFT", "999.00")
    posting("CAP", "2026-09-12", "2026-09", "REVERSED", "50.00")
    return (",".join(headers) + "\n" + "\n".join(rows) + "\n").encode("utf-8")


def _baseline_program(steps, fields=None):
    """A turn's saved baseline steps and output fields, closed by a join of the two baseline tables.

    The saved programs join those tables onto every adjustment row. The join here is the
    test's own: one record that holds the same six fields.
    """
    return {
        "version": "tabular-relate-v2",
        "datasets": [{"alias": "ledger", "document_id": "doc-04"}],
        "steps": deepcopy(steps) + [{
            "id": "baseline", "op": "join", "left": "baseline_total", "right": "baseline_programs_keyed",
            "how": "left", "cardinality": "one_to_one",
            "on": [{"left": "baseline_total.recon_key", "right": "baseline_programs_keyed.recon_key"}],
        }],
        "result": "baseline",
        "output": {"version": "tabular-transform-v2", "fields": deepcopy(fields or TRE09["baseline_output_fields"])},
    }


def _established(program, result):
    return [{
        "position": 0, "question": TRE09["turn_1_calculation_question"], "program": program,
        "figures": relational_result_figures(result),
    }]


def test_the_two_turns_filters_select_the_published_counts_and_totals():
    first = run(_baseline_program(TRE09["turn_1_baseline_steps"]), {"doc-04": _ledger()})
    second = run(_baseline_program(TRE09["turn_2_baseline_steps"]), {"doc-04": _ledger()})
    for result, turn in ((first, "turn_1"), (second, "turn_2")):
        figures = relational_result_figures(result)
        assert figures["baseline_posting_count"] == TRE09["published"][turn]["baseline_posting_count"]
        assert figures["baseline_total_usd"] == Decimal(TRE09["published"][turn]["baseline_total_usd"])
        # A label is not a figure: only number fields are.
        assert "reporting_period" not in figures
    # Both programs write the same six output fields, and all sixteen step IDs they share.
    assert first["columns"] == second["columns"]
    assert "ledger_september" in TRE09["step_ids_both_programs_define"]
    # The second turn's question named the column the second program filters by.
    assert "reporting_period is 2026-09" in TRE09["turn_2_calculation_question"]
    assert "reporting_period" not in TRE09["turn_1_calculation_question"]


def test_the_second_turns_program_is_returned_for_the_figures_it_changed():
    first_program = normalize_relational_spec(_baseline_program(TRE09["turn_1_baseline_steps"]), ["doc-04"])
    second_program = normalize_relational_spec(_baseline_program(TRE09["turn_2_baseline_steps"]), ["doc-04"])
    first = run(first_program, {"doc-04": _ledger()})
    second = run(second_program, {"doc-04": _ledger()})
    finding = relational_established_figure_changes(second_program, second, _established(first_program, first))
    assert finding.code == ESTABLISHED_FIGURE_CHANGED
    assert finding.detail == {"check": "established_figure", "step_op": "output", "missing_count": 4, "value_count": 5}
    changed = {item["field"]: item for item in finding.feedback["figures_that_changed"]}
    assert changed["baseline_total_usd"] == {
        "field": "baseline_total_usd", "this_result": "18392.02",
        "established": [{"established_program": 0, "value": "17292.02"}],
    }
    assert (changed["baseline_posting_count"]["this_result"], changed["baseline_posting_count"]["established"][0]["value"]) == ("23", "21")
    # The two postings were one OPS and one CAP: those program baselines changed, RES did not.
    assert set(changed) == {"baseline_total_usd", "baseline_posting_count", "baseline_ops_usd", "baseline_cap_usd"}
    # Of the steps the figures derive from, one is defined differently: the filter, as saved.
    (differs,) = finding.feedback["steps_the_figures_derive_from_that_both_programs_name_and_define_differently"]
    assert differs == {
        "step": "ledger_september", "established_program": 0,
        "established": TRE09["turn_1_baseline_steps"][0], "this_program": TRE09["turn_2_baseline_steps"][0],
    }
    assert finding.feedback["questions_the_established_programs_answered"] == [
        {"established_program": 0, "question": TRE09["turn_1_calculation_question"]},
    ]
    assert finding.feedback["rule_broken"] == _relational().ESTABLISHED_FIGURE_RULE
    # It is a finding its author is given, with detail, and a program fault if the step ends on it.
    native = _native()
    correction = native._safe_program_correction(finding)
    assert (correction["category"], correction["check"]) == (ESTABLISHED_FIGURE_CHANGED, "established_figure")
    assert finding_has_detail(correction) is True
    failure = native._failure({"step_id": "calculate"}, finding, "execution")["failure"]
    assert failure["calculation_cause"] == "calculation_program_invalid" and failure["calculation_revisable"] is True
    # The log keeps codes and counts: no figure, no field name.
    logged = json.dumps(_relational().native_error_diagnostics(finding))
    assert "18392" not in logged and "baseline" not in logged


def test_the_program_that_keeps_the_established_filter_keeps_the_figures():
    first_program = _baseline_program(TRE09["turn_1_baseline_steps"])
    first = run(first_program, {"doc-04": _ledger()})
    # The second turn's steps, in their own order, with the first turn's filter.
    kept_steps = [deepcopy(TRE09["turn_1_baseline_steps"][0])] + deepcopy(TRE09["turn_2_baseline_steps"][1:])
    kept_program = _baseline_program(kept_steps)
    kept = run(kept_program, {"doc-04": _ledger()})
    assert relational_result_figures(kept) == relational_result_figures(first)
    assert relational_established_figure_changes(kept_program, kept, _established(first_program, first)) is None
    assert kept["records"][0]["baseline_total_usd"] == 17292.02 and kept["records"][0]["baseline_posting_count"] == 21


def test_a_different_figure_under_another_name_is_not_a_finding():
    first_program = _baseline_program(TRE09["turn_1_baseline_steps"])
    first = run(first_program, {"doc-04": _ledger()})
    renamed = deepcopy(TRE09["baseline_output_fields"])
    for field in renamed[1:]:
        field["name"] = f"reporting_period_{field['name']}"
    other_program = _baseline_program(TRE09["turn_2_baseline_steps"], renamed)
    other = run(other_program, {"doc-04": _ledger()})
    assert relational_result_figures(other)["reporting_period_baseline_total_usd"] == Decimal("18392.02")
    assert relational_established_figure_changes(other_program, other, _established(first_program, first)) is None
    # Nothing established, or an established program that published no figure, compares nothing.
    second_program = _baseline_program(TRE09["turn_2_baseline_steps"])
    second = run(second_program, {"doc-04": _ledger()})
    assert relational_established_figure_changes(second_program, second, []) is None
    assert relational_established_figure_changes(second_program, second, [{
        "position": 0, "question": "", "program": first_program, "figures": {},
    }]) is None
    # A figure that equals any established publication of its name is kept.
    both = _established(first_program, first) + [{
        "position": 1, "question": "The same baseline, by reporting period.", "program": second_program,
        "figures": relational_result_figures(second),
    }]
    assert relational_established_figure_changes(second_program, second, both) is None


def test_what_a_figure_is():
    columns = [
        {"name": "total", "value_type": "number"}, {"name": "count", "value_type": "integer"},
        {"name": "label", "value_type": "string"}, {"name": "by_record", "value_type": "number"},
        {"name": "unvalued", "value_type": "number"}, {"name": "flag", "value_type": "boolean"},
    ]
    records = [
        {"total": "17292.020", "count": 21, "label": "2026-09", "by_record": 1, "unvalued": None, "flag": True},
        {"total": 17292.02, "count": 21, "label": "2026-09", "by_record": 2, "unvalued": None, "flag": True},
    ]
    # One value in every record, read as a number however it is written; nothing else.
    assert relational_result_figures({"columns": columns, "records": records}) == {
        "total": Decimal("17292.02"), "count": Decimal("21"),
    }
    assert relational_result_figures({"columns": columns, "records": []}) == {}
    assert relational_result_figures(None) == {}
    # A field left without a value for want of a rule is not a changed figure.
    program = _baseline_program(TRE09["turn_1_baseline_steps"])
    unvalued = {"columns": columns[:1], "records": [{"total": None}]}
    assert relational_established_figure_changes(program, unvalued, [{
        "position": 0, "question": "", "program": program, "figures": {"total": Decimal("1")},
    }]) is None


def test_the_author_is_told_that_published_figures_are_checked():
    native = _native()
    program = _baseline_program(TRE09["turn_1_baseline_steps"])
    # As the step gives it: the program, its question, and the figures it publishes now.
    established = [{
        "question": TRE09["turn_1_calculation_question"], "program": program,
        "figures": {"baseline_total_usd": "17292.02", "baseline_posting_count": "21"},
    }]
    prompt = json.loads(native._prepared_program_prompt(
        TRE09["turn_2_calculation_question"], {"version": "tabular-calculation-context-v1"}, {"type": "object"},
        established=established,
    ))
    assert prompt["established_programs"] == established
    assert "in figures" in prompt["instructions"] and "That is checked" in prompt["instructions"]
    assert "another field name" in prompt["instructions"]
    # A finding with a closer look says so where its author reads the finding.
    correction = {
        "category": "relational_column_missing", "check": "column_missing", "step_index": 0,
        "program": program, "feedback": {"missing_columns": ["ledger.x"], native.CLOSER_LOOK: {"part": "step"}},
    }
    with_look = json.loads(native._prepared_program_prompt(
        "q", {"version": "tabular-calculation-context-v1"}, {"type": "object"}, correction=correction,
    ))
    assert "rejection.feedback.closer_look" in with_look["instructions"]
    assert with_look["rejection"]["feedback"][native.CLOSER_LOOK] == {"part": "step"}
    del correction["feedback"][native.CLOSER_LOOK]
    plain = json.loads(native._prepared_program_prompt(
        "q", {"version": "tabular-calculation-context-v1"}, {"type": "object"}, correction=correction,
    ))
    assert "closer_look" not in plain["instructions"]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
