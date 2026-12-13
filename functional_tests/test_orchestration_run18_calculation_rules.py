#!/usr/bin/env python3
# test_orchestration_run18_calculation_rules.py
"""
Functional test for run 18 finding 6: calculations that ended calculation_rule_undefined.
Version: 1.0.190
Implemented in: 1.0.88
Whether a rule statement stands is decided by whether its author holds a program, in: 1.0.161

This test ensures that the three causes found in run 18 are answered with typed facts:

- TRE-14 a1: the preparation lists the distinct values of a column of text alone, within the
  table's existing byte budget, and says by a closed reason when a list is cut, including when
  the whole preparation's size limit withdraws it. A rule statement that names a column the
  preparation holds is refuted.
- TRIB-04 a2: a column finding whose prefix is the program's own but not one the step's input
  holds names the prefixes the input holds, what that prefix names (a dataset, or a step and
  the prefixes its output keeps) and the input's columns of the same name. One pass reports
  every such column, before the run and during it alike.
- TRIB-04 a1: a rule the server refuted as declarable does not stand when its author, which
  holds a program, states it again. The refusal is returned again with what that program
  lacks to state the rule (its rule_fields gap). Only a statement the server cannot refute
  stands: from 1.0.161, one made by an author that holds no program, after it was told what
  a program can do.
- From 1.0.176 a text value longer than the short lists take is listed too, apart, under
  long_text_values (run 22, TRE-10 t2).

And two findings of run 18A: a calculation failure is stated for any calculation, not as a
financial one, and the ask for the rule is made only in the attempt's reply, never in the
step's own failure, which the step list shows before any next attempt is decided.
"""

from copy import deepcopy
import importlib
import json
import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from functions_orchestration_result_contracts import canonical_bytes  # noqa: E402
from functions_tabular_merge import (  # noqa: E402
    TABULAR_CALCULATION_CONTEXT_MAX_BYTES, TABULAR_TEXT_VALUES_NOT_LISTED, TabularMergeLimits,
    TabularMergeSource, prepare_tabular_source_context, withdraw_text_column_listings,
)
from functions_tabular_relational import (  # noqa: E402
    EXPRESSION_FOR_NO_VALUE, TabularRelationalError, check_relational_columns, normalize_relational_spec,
    relational_program_findings, relational_rule_fields_gap, with_operation_version,
)
from test_tabular_relational_calculations import field, run, transform  # noqa: E402

# The module itself, for the limits a test reads or patches.
merge = importlib.import_module("functions_tabular_merge")


def _native():
    return importlib.import_module("functions_orchestration_native_results")


def _profile(content, alias="rules"):
    source = TabularMergeSource(alias, f"{alias}.csv", lambda: content)
    return prepare_tabular_source_context(source, {
        "alias": alias, "document_id": alias, "context_columns": [], "key_profiles": [],
    }, limits=TabularMergeLimits())


# --- TRE-14 a1: a text column's values ---------------------------------------------------------

RULES_TABLE = (
    "line,source_rule,amount\n"
    "1,FAR 15.404,100\n2,DFARS 215,250\n3,FAR 15.404,75\n4,agency supplement,10\n"
).encode()


def test_a_text_columns_distinct_values_are_listed_with_how_often_each_occurs():
    context = _profile(RULES_TABLE)
    by_column = {item["column"]: item for item in context["column_values"]}
    assert by_column["source_rule"] == {
        "column": "source_rule", "text": 4, "reads_as": "text", "text_values": [
            {"value": "FAR 15.404", "count": 2}, {"value": "DFARS 215", "count": 1},
            {"value": "agency supplement", "count": 1},
        ],
    }
    # A number column lists nothing; its cells are numbers.
    assert "text_values" not in by_column["amount"] and "text_values_not_listed" not in by_column["amount"]
    # With the values in view, a program names them exactly.
    spec = {
        "version": "tabular-relate-v1", "datasets": [{"alias": "rules", "document_id": "rules"}],
        "steps": [{"id": "far", "op": "filter", "input": "rules", "predicate": {
            "op": "eq", "left": {"source": "rules.source_rule"}, "right": {"value": "FAR 15.404"},
        }}],
        "result": "far", "output": transform(field("line", "rules.line")),
    }
    assert run(spec, {"rules": RULES_TABLE})["records"] == [{"line": "1"}, {"line": "3"}]


def test_each_cut_of_a_text_columns_list_is_reported_by_a_closed_reason(monkeypatch):
    assert TABULAR_TEXT_VALUES_NOT_LISTED == ("more_distinct_values_than_listed", "table_limit", "preparation_limit")
    many = "code\n" + "".join(f"c{index}\n" for index in range(merge.TABULAR_COLUMN_TEXT_VALUES_MAX + 1))
    (entry,) = _profile(many.encode())["column_values"]
    assert entry["text_values_not_listed"] == "more_distinct_values_than_listed" and "text_values" not in entry
    long_text = "note\n" + "x" * (merge.TABULAR_COLUMN_TEXT_VALUE_MAX_LENGTH + 1) + "\nshort\n"
    (entry,) = _profile(long_text.encode())["column_values"]
    # From 1.0.176 a value longer than the short lists take is listed apart, under
    # long_text_values, and is no longer only counted (run 22, TRE-10 t2).
    assert entry["text_values"] == [{"value": "short", "count": 1}]
    assert entry["long_text_values"] == [
        {"value": "x" * (merge.TABULAR_COLUMN_TEXT_VALUE_MAX_LENGTH + 1), "count": 1},
    ] and "text_longer_than_listed" not in entry
    # The table's budget goes to the text among numbers first, then to text columns, in
    # column order: the text column written first is the one cut.
    monkeypatch.setattr(merge, "TABULAR_COLUMN_TEXT_VALUES_MAX_BYTES", 40)
    context = _profile(b"label,amount\npending approval,1\nother,N/A\n")
    label, amount = context["column_values"]
    assert amount["text_values"] == [{"value": "N/A", "count": 1}]
    assert label["text_values_not_listed"] == "table_limit" and "text_values" not in label


def _wide_table(marker):
    # Fifty distinct values per column, each written with non-ASCII letters: they fit the
    # table's own budget, which counts UTF-8, and the preparation counts them escaped.
    rows = [f"{marker}{index:02d}{'é' * 100},{index:02d}{'ü' * 100}" for index in range(50)]
    return ("source_rule,note\n" + "\n".join(rows) + "\n").encode()


def test_the_preparations_size_limit_withdraws_text_column_lists_last_first():
    datasets = [_profile(_wide_table("a"), "first"), _profile(_wide_table("b"), "second")]
    assert all("text_values" in entry for dataset in datasets for entry in dataset["column_values"])
    whole = {"version": "tabular-calculation-context-v1", "datasets": datasets, "profile_sha256": "0" * 64}
    size = len(canonical_bytes(whole))
    assert size > TABULAR_CALCULATION_CONTEXT_MAX_BYTES

    def measure(value):
        return len(canonical_bytes(value))

    remaining = withdraw_text_column_listings(datasets, size, TABULAR_CALCULATION_CONTEXT_MAX_BYTES, measure)
    # The running total is the whole's size, exactly, and it fits now.
    assert remaining == len(canonical_bytes(whole)) <= TABULAR_CALCULATION_CONTEXT_MAX_BYTES
    reasons = [
        entry.get("text_values_not_listed") for dataset in datasets for entry in dataset["column_values"]
    ]
    # The last lists gave way, and only as many as the limit needed; each says why.
    assert reasons[0] is None and reasons[-1] == "preparation_limit"
    assert reasons == sorted(reasons, key=lambda reason: reason is not None)
    withdrawn = [entry for dataset in datasets for entry in dataset["column_values"] if entry.get("text_values_not_listed")]
    assert all("text_values" not in entry and entry["text"] == 50 for entry in withdrawn)
    # Text among numbers keeps its list: it was listed before text columns were.
    mixed = [{"column_values": [{"column": "amount", "numeric_text": 2, "text": 1, "text_values": [
        {"value": "N/A" * 400, "count": 1},
    ]}]}]
    assert withdraw_text_column_listings(mixed, 10 ** 6, 10, measure) == 10 ** 6
    assert "text_values" in mixed[0]["column_values"][0]


def test_a_preparation_too_large_with_text_lists_is_kept_by_withdrawing_them(monkeypatch):
    harness = importlib.import_module("test_orchestration_relational_results")
    native_harness = importlib.import_module("test_orchestration_native_results")
    with native_harness.bridge_runtime(monkeypatch) as runtime:
        harness.prepare(runtime)
        for identifier, marker in (("source-1", "a"), ("source-2", "b")):
            path = f"{native_harness.USER}/{'orders' if identifier == 'source-1' else 'prices'}.csv"
            runtime.native.blobs.values[("user-documents", path)]["bytes"] = _wide_table(marker)
        runtime.bound = runtime.module.build_native_orchestration_bridge(native_operation="prepare")
        runtime.step["arguments"] = {
            "question": "Prepare the complete rule context.",
            "native_operation": "prepare", "document_ids": ["source-1", "source-2"],
            "preparation_request": {"version": "tabular-context-request-v1", "datasets": [
                {"alias": "first", "document_id": "source-1", "context_columns": [], "key_profiles": []},
                {"alias": "second", "document_id": "source-2", "context_columns": [], "key_profiles": []},
            ]},
        }
        runtime.step["outputs"] = [
            {"name": output.name, "kind": output.kind} for output in runtime.bound.output_specs
        ]
        result = native_harness.execute(runtime)
        # Before 1.0.88 nothing was listed for these columns. Listed, the two tables exceed
        # the preparation's limit; the last lists give way and the preparation completes.
        assert result["status"] == "completed", result
        context = runtime.service.open_result(result["task_result"].output("context")).read_value()
        assert len(canonical_bytes(context)) <= TABULAR_CALCULATION_CONTEXT_MAX_BYTES
        first, second = (dataset["column_values"] for dataset in context["datasets"])
        assert "text_values" in first[0] and second[-1]["text_values_not_listed"] == "preparation_limit"


# --- TRE-14 a1: a rule that names a prepared column ---------------------------------------------

def _statement(name, missing="rule", reason="No source defines it."):
    return {"cannot_be_written": {"missing": missing, "name": name, "reason": reason}}


def _refused(statement, headers, told=(), **kwargs):
    native = _native()
    with pytest.raises(TabularRelationalError) as error:
        native._judge_author_statement(statement, headers, list(told), **kwargs)
    assert error.value.code == native.STATEMENT_REFUTED
    return error.value


def _told(error, program=None):
    native = _native()
    return native._told({**native._safe_program_correction(error), "program": program or {}})


def test_a_rule_named_as_a_column_the_preparation_holds_does_not_stand():
    headers = {"rules": ["line", "source_rule", "amount"]}
    first = _refused(_statement("materiality threshold"), headers)
    told = [_told(first)]
    # Another rule after the program part stands, unless the preparation holds it as a column.
    for name in ("source_rule", "rules.source_rule"):
        error = _refused(_statement(name), headers, told)
        assert error.detail == {"check": "statement_rule_declarable"}
        assert error.feedback["datasets_holding_a_column_of_this_name"] == ["rules"]
        assert "statement_made_again" not in error.feedback
    assert _native()._judge_author_statement(_statement("valuation basis"), headers, told) == {
        "missing": "rule", "name": "valuation basis",
    }


# --- TRIB-04 a2: names of step outputs ----------------------------------------------------------

LEDGER_HEADERS = {"ledger": ["program", "month", "amount"], "adjustments": ["adjustment_id", "program_code", "delta"]}


def _step_prefixed_program():
    """Two filter steps joined, read by the steps' ids: the shape of TRIB-04 a2's program."""
    spec = {
        "version": "tabular-relate-v1",
        "datasets": [{"alias": "ledger", "document_id": "ledger"},
                     {"alias": "adjustments", "document_id": "adjustments"}],
        "steps": [
            {"id": "sep_posted", "op": "filter", "input": "ledger", "predicate": {
                "op": "eq", "left": {"source": "ledger.month"}, "right": {"value": "SEP"}}},
            {"id": "in_scope_adjustments", "op": "filter", "input": "adjustments", "predicate": True},
            {"id": "matched", "op": "join", "left": "sep_posted", "right": "in_scope_adjustments",
             "how": "left", "cardinality": "one_to_many",
             "on": [{"left": "ledger.program", "right": "adjustments.program_code"}]},
            {"id": "valued", "op": "derive", "input": "matched", "transform": transform(
                field("adjustment", "in_scope_adjustments.adjustment_id", nullable=True),
                field("posted", "sep_posted.amount"),
            )},
        ],
        "result": "valued",
        "output": transform(field("program", "sep_posted.program"), field("adjustment", "valued.adjustment", nullable=True)),
    }
    return with_operation_version(spec)[0]


def test_a_step_id_prefix_is_answered_with_the_prefixes_the_input_holds():
    findings = relational_program_findings(_step_prefixed_program(), ["ledger", "adjustments"], LEDGER_HEADERS)
    # One pass reports every such column: the derive's two and the output's one.
    assert [(error.detail["category"], error.detail["role"]) for error in findings] == [
        ("prefix_not_in_input", "derive_expression"), ("prefix_not_in_input", "output_expression"),
    ]
    derive = findings[0].feedback
    assert derive["missing_columns"] == ["in_scope_adjustments.adjustment_id", "sep_posted.amount"]
    assert derive["prefixes_in_input"] == ["adjustments", "ledger"]
    assert derive["prefixes_not_in_input"] == [
        {"prefix": "in_scope_adjustments", "is": "step", "op": "filter",
         "its_output_columns_are_named": ["adjustments"], "columns_named_by_this_step": []},
        {"prefix": "sep_posted", "is": "step", "op": "filter",
         "its_output_columns_are_named": ["ledger"], "columns_named_by_this_step": []},
    ]
    assert derive["same_name_in_input"] == {
        "in_scope_adjustments.adjustment_id": ["adjustments.adjustment_id"],
        "sep_posted.amount": ["ledger.amount"],
    }
    output = findings[1].feedback
    assert output["prefixes_in_input"] == ["adjustments", "ledger", "valued"]
    assert output["same_name_in_input"] == {"sep_posted.program": ["ledger.program"]}
    # The location the run log keeps is unchanged: the first name's category and counts.
    assert findings[0].detail == {
        "check": "column_missing", "role": "derive_expression", "missing_count": 2,
        "category": "prefix_not_in_input", "step_index": 3, "step_op": "derive",
    }
    assert "sep_posted" not in json.dumps(findings[0].detail)


def test_the_run_answers_a_step_id_prefix_the_same_way_and_a_dataset_prefix_as_a_dataset():
    sources = {
        "ledger": b"program,month,amount\nP1,SEP,10\nP2,AUG,20\n",
        "adjustments": b"adjustment_id,program_code,delta\nA1,P1,3\n",
    }
    # A join key read by the step's id: the run finds it as the check before the run does.
    keyed = _step_prefixed_program()
    keyed["steps"][2]["on"] = [{"left": "sep_posted.program", "right": "adjustments.program_code"}]
    with pytest.raises(TabularRelationalError) as error:
        run(keyed, sources)
    assert (error.value.detail["category"], error.value.detail["role"]) == ("prefix_not_in_input", "join_left_key")
    assert error.value.feedback["prefixes_in_input"] == ["ledger"]
    assert error.value.feedback["prefixes_not_in_input"] == [{
        "prefix": "sep_posted", "is": "step", "op": "filter",
        "its_output_columns_are_named": ["ledger"], "columns_named_by_this_step": [],
    }]
    assert error.value.feedback["same_name_in_input"] == {"sep_posted.program": ["ledger.program"]}
    preflight = relational_program_findings(keyed, ["ledger", "adjustments"], LEDGER_HEADERS)[0]
    assert (preflight.detail, preflight.feedback) == (error.value.detail, error.value.feedback)
    # A dataset alias the input does not hold is a dataset; a later step's output is not known.
    program = _step_prefixed_program()
    program["steps"][3]["transform"] = transform(
        field("adjustment", "adjustments.adjustment_id", nullable=True), field("posted", "ledger.amount"),
    )
    program["steps"].insert(0, {"id": "early", "op": "filter", "input": "ledger", "predicate": {
        "op": "is_null", "value": {"source": "adjustments.delta"}}})
    program["steps"][1]["input"] = "early"
    program["output"] = transform(field("program", "ledger.program"), field("later", "valued.adjustment", nullable=True))
    program["steps"][1]["predicate"] = {"op": "eq", "left": {"source": "valued.posted"}, "right": {"value": 1}}
    with pytest.raises(TabularRelationalError) as error:
        check_relational_columns(normalize_relational_spec(program), LEDGER_HEADERS)
    feedback = error.value.feedback
    assert feedback["prefixes_in_input"] == ["ledger"]
    assert feedback["prefixes_not_in_input"] == [{"prefix": "adjustments", "is": "dataset"}]
    findings = relational_program_findings(program, ["ledger", "adjustments"], LEDGER_HEADERS)
    later = next(item for item in findings if item.detail.get("step_index") == 1)
    assert later.feedback["prefixes_not_in_input"] == [
        {"prefix": "valued", "is": "step", "op": "derive", "output_known": False},
    ]


def test_names_of_more_than_one_kind_in_one_finding_each_say_which():
    spec = _step_prefixed_program()
    spec["steps"][3]["transform"] = transform(
        field("adjustment", "in_scope_adjustments.adjustment_id", nullable=True), field("posted", "ledger.amountt"),
    )
    derive = relational_program_findings(spec, ["ledger", "adjustments"], LEDGER_HEADERS)[0].feedback
    assert derive["missing_column_categories"] == {
        "in_scope_adjustments.adjustment_id": "prefix_not_in_input", "ledger.amountt": "name_not_in_prefix",
    }
    assert set(derive["same_name_in_input"]) == {"in_scope_adjustments.adjustment_id"}


# --- TRIB-04 a1: a refuted rule stated again ----------------------------------------------------

RULE = "invoice USD valuation basis"


def _declaring(fields_written, fields_named):
    """A program that states the rule and names the fields it leaves without a value."""
    return {
        "version": "tabular-relate-v2",
        "datasets": [{"alias": "ledger", "document_id": "ledger"}],
        "steps": [{"id": "kept", "op": "filter", "input": "ledger", "predicate": True}],
        "result": "kept",
        "output": transform(field("program", "ledger.program"), *[
            field(name, expression=deepcopy(EXPRESSION_FOR_NO_VALUE), value_type="number", nullable=True)
            for name in fields_written
        ]),
        "rules_not_defined": [{"name": RULE, "reason": "No source states one.", "fields": list(fields_named)}],
    }


def test_a_rule_refuted_as_declarable_is_refused_again_with_its_programs_rule_fields_gap():
    headers = {"ledger": ["program", "amount"]}
    named = ["invoice_value_usd", "obligation_to_invoice_variance_usd", "invoice_to_ledger_variance_usd"]
    # Call 1: the rule is stated, and answered with the program part that states it.
    first = _refused(_statement(RULE), headers)
    assert first.detail == {"check": "statement_rule_declarable"}
    # 1.0.161: an author that holds no program is taken at its word the next time.
    assert first.feedback["statement_stands_when_made_again"] is True
    told = [_told(first)]
    # Call 2: a program states the rule and names fields its output does not write.
    program = _declaring([], named)
    (rule_fields,) = relational_program_findings(program, ["ledger"], headers)
    assert (rule_fields.code, rule_fields.detail["check"]) == ("relational_spec_invalid", "rule_fields")
    assert rule_fields.feedback["fields_the_output_does_not_write"] == named
    assert rule_fields.feedback["fields_the_output_writes"] == ["program"]
    assert rule_fields.feedback["expression_for_no_value"] == {"value": None}
    told.append(_told(rule_fields, program))
    # Call 3: the same rule again. Before 1.0.88 it stood and the step ended
    # calculation_rule_undefined; now it is refused again with that program's gap.
    again = _refused(_statement(RULE), headers, told, last_program=program)
    assert again.detail == {"check": "statement_rule_declarable"}
    assert again.feedback["statement_made_again"] is True
    # It holds a program now, so the statement does not stand however often it is made.
    assert again.feedback["statement_stands_when_made_again"] is False
    gap = again.feedback["last_program"]
    assert gap["written"] is True and gap["rules_not_defined"] == [RULE]
    assert gap["fields_the_output_writes"] == ["program"]
    assert gap["rule_fields_gap"] == [{"rule": RULE, "fields_the_output_does_not_write": named}]
    # What the output writes and how a field holds no value are said once, not for each rule.
    assert gap["expression_for_no_value"] == {"value": None}
    assert gap["rule_broken"] == rule_fields.feedback["rule_broken"]
    # The refusal is new to the author, so it is asked again; the same refusal again is not.
    native = _native()
    assert native._finding_identity(native._safe_program_correction(again)) != native._finding_identity(
        native._safe_program_correction(first)
    )
    # Call 4: the program that writes those fields without a value passes, and runs.
    fixed = _declaring(named, named)
    assert relational_program_findings(fixed, ["ledger"], headers) == []
    assert relational_rule_fields_gap(fixed)["rule_fields_gap"] == []
    result = run(fixed, {"ledger": b"program,amount\nP1,10\n"})
    assert result["records"] == [{"program": "P1", **dict.fromkeys(named)}]
    assert result["rules_not_defined"][0]["name"] == RULE


def test_the_rule_gap_is_read_from_a_program_as_written():
    assert relational_rule_fields_gap(None) == {"written": False}
    assert relational_rule_fields_gap({"output": "not a transform", "rules_not_defined": "x"}) == {
        "written": True, "rules_not_defined": [], "fields_the_output_writes": [], "rule_fields_gap": [],
    }
    program = _declaring(["a"], ["a", "b"])
    program["output"]["fields"][1]["nullable"] = False
    (gap,) = relational_rule_fields_gap(program)["rule_fields_gap"]
    assert gap["fields_the_output_does_not_write"] == ["b"] and gap["fields_declared_nullable_false"] == ["a"]


def test_only_a_statement_the_server_cannot_refute_is_calculation_rule_undefined():
    native = _native()
    schema = importlib.import_module("functions_orchestration_schema")
    refused = _refused(_statement(RULE), {})
    told = [_told(refused)]
    stands = native._judge_author_statement(_statement("materiality threshold"), {}, told)
    standing = TabularRelationalError(native.PROGRAM_NOT_EXPRESSIBLE, detail={"check": "author_statement"},
                                      feedback={"author_reason": "No source states it.", **stands})
    failure = native._failure({"step_id": "calculate"}, standing, "execution")["failure"]
    assert failure["calculation_cause"] == "calculation_rule_undefined"
    assert schema.safe_failure(failure)["code"] == "calculation_rule_undefined"
    # 1.0.161: the name plays no part. With no program, the same rule made again stands too.
    assert native._judge_author_statement(_statement(RULE), {}, told) == {"missing": "rule", "name": RULE}
    # A refused statement is a finding for its author, never that outcome: any rule stated by
    # an author that holds a program, under whatever name.
    for name in (RULE, "materiality threshold"):
        again = _refused(_statement(name), {}, told, last_program=_declaring([], []))
        assert native._failure({"step_id": "calculate"}, again, "execution")["failure"]["calculation_cause"] != (
            "calculation_rule_undefined"
        )


# --- Run 18A: what a calculation failure says, and where -------------------------------------

ASK_FOR_THE_RULE = "Say which rule to use and ask again."


def test_a_calculation_failure_is_stated_for_any_calculation():
    """FAA-04, a gate turnaround-time calculation, was told no financial result was published."""
    schema = importlib.import_module("functions_orchestration_schema")
    assert schema.build_failure("calculation_program_invalid")["message"] == (
        "The complete calculation could not be expressed by a valid deterministic program, so no "
        "calculated result was published."
    )


def test_only_the_reply_asks_for_the_rule_never_the_steps_own_failure():
    """The step list shows a step's failure as it happens, before any next attempt is decided."""
    native = _native()
    schema = importlib.import_module("functions_orchestration_schema")
    told = [_told(_refused(_statement(RULE), {}))]
    stands = native._judge_author_statement(_statement("materiality threshold"), {}, told)
    standing = TabularRelationalError(native.PROGRAM_NOT_EXPRESSIBLE, detail={"check": "author_statement"},
                                      feedback={"author_reason": "No source states it.", **stands})
    result = native._failure({"step_id": "calculate"}, standing, "execution")
    fact = schema.FAILURE_MESSAGES["calculation_rule_undefined"]
    # The step's summary, its error and its failure state only what happened.
    assert result["summary"] == result["error"] == fact
    assert schema.safe_failure(result["failure"])["message"] == fact
    assert ASK_FOR_THE_RULE not in json.dumps(result)
    # The reply of the attempt says what the person can do, in its closing, only where they can
    # take it (from 1.0.190): not when the server goes on to another attempt by itself.
    assert schema.failure_causes([result["failure"]]) == [fact]
    assert schema.failure_explanation(
        [result["failure"]], disposition=schema.TURN_PERSON_MAY_ACT, recovery={"eligible": False},
    ) == f"I couldn't complete this request.\n\n{fact}\n\n{ASK_FOR_THE_RULE}"
    assert schema.failure_explanation(
        [result["failure"]], disposition=schema.TURN_SERVER_CONTINUES, recovery={"eligible": True},
    ) == f"I couldn't complete this request.\n\n{fact}\n\n{schema.SERVER_CONTINUES_CLOSING}"
    # Another calculation failure gains nothing.
    invalid = schema.build_failure("calculation_program_invalid")
    assert schema.failure_causes([invalid]) == [invalid["message"]]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
