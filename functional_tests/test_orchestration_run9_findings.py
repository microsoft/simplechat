#!/usr/bin/env python3
# test_orchestration_run9_findings.py
"""
Functional test for the findings of the fifth test run (build 0.261.514).
Version: 1.0.55
Implemented in: 0.261.524
A field declared non-nullable that holds no value is a counted finding, in: 1.0.55
The route passes earlier results on its one planning path (1.0.193 removed the second), in: 1.0.200

This test ensures that an evaluation finding names the field, the columns it reads and the rows
it refused; that an empty cell in a number field that may be empty is no value, not an error;
that findings the evidence check left out do not make a document analysis partial; that a step
which reads only a composed result declares no tabular requirement; that a file commit starts
with a whole lease; that the log keeps the server codes added with 0.261.514; that a
calculation's author is given the programs accepted earlier in the conversation; and that the
plan card hides its approval controls once the server has started the run. It also ensures
that an empty cell is no value in every program and is counted in the coverage; that a
column's decimal mark is read from the whole column, the same for every program; and that
the planner is told what each earlier result is, so a later turn can read it instead of
calculating it again.
"""

import importlib
import json
from copy import deepcopy
import logging
import os
import sys
import types

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from functions_tabular_relational import TabularRelationalError  # noqa: E402
from functions_tabular_transformations import (  # noqa: E402
    TabularTransformationEvaluationError, evaluate_tabular_transformation_row,
)
from test_tabular_relational_calculations import field, join_spec, run, transform  # noqa: E402


def _read(*parts):
    with open(os.path.join(str(APP_ROOT), *parts), encoding="utf-8") as handle:
        return handle.read()


def test_an_evaluation_finding_names_the_field_its_columns_and_the_rows():
    native = importlib.import_module("functions_orchestration_native_results")
    sources = {
        "sales": b"code,quantity\n007,3\n008,n/a\n009,n/a\n", "catalog": b"sku,price\n007,0.10\n008,0.20\n009,0.30\n",
    }
    with pytest.raises(TabularTransformationEvaluationError) as error:
        run(join_spec(), sources)
    # Two of the three rows hold text where a number is read: the author is told both numbers.
    assert error.value.detail["unreadable_value_count"] == 2 and error.value.detail["value_count"] == 3
    assert error.value.feedback["field"] == "amount"
    assert error.value.feedback["operand"] == {"column": "sales.quantity"}
    assert error.value.feedback["columns_the_field_reads"] == ["catalog.price", "sales.quantity"]
    correction = native._evaluation_correction(error.value)
    assert correction["feedback"] == error.value.feedback and correction["origin"] == "evaluation"
    # The names are the author's own and stay out of the loggable detail.
    assert "amount" not in json.dumps(error.value.detail) and "quantity" not in json.dumps(error.value.detail)
    # Two findings about two different fields are two findings, so neither is a repeat.
    other = dict(correction, feedback={**correction["feedback"], "field": "another"})
    assert native._finding_identity(correction) != native._finding_identity(other)


def test_an_empty_cell_in_a_field_that_may_be_empty_is_no_value():
    def number(nullable):
        spec = transform(field("total", "amount", value_type="number"))
        spec["fields"][0]["nullable"] = nullable
        return spec

    assert evaluate_tabular_transformation_row(number(True), {"amount": ""}) == {"total": None}
    assert evaluate_tabular_transformation_row(number(True), {"amount": None}) == {"total": None}
    assert evaluate_tabular_transformation_row(number(True), {"amount": "12.50"})["total"] is not None
    # A field declared non-nullable still refuses it, and now says which field.
    with pytest.raises(TabularTransformationEvaluationError) as refused:
        evaluate_tabular_transformation_row(number(False), {"amount": ""})
    assert refused.value.feedback["field"] == "total" and refused.value.feedback["field_declared_nullable"] is False
    assert refused.value.feedback["columns_the_field_reads"] == ["amount"]
    # Text that is not a number is still an error: only "no value" changed.
    with pytest.raises(TabularTransformationEvaluationError):
        evaluate_tabular_transformation_row(number(True), {"amount": "n/a"})


def test_findings_the_evidence_check_left_out_do_not_make_an_analysis_partial():
    results = importlib.import_module("functions_document_analysis_results")
    assert results.ADJUDICATED_ISSUE_CODES == {
        "unmatched_evidence", "missing_evidence", "invalid_evidence_reference",
    }
    # A malformed finding still makes the analysis partial, which is what sends its window
    # back to be repaired. So do a disagreement between windows and a source that was not read.
    for still_partial in (
        "invalid_identity", "invalid_values", "invalid_caveats", "invalid_issues", "invalid_status",
        "conflicting_values", "incomplete_source", "no_source_windows", "candidate_replay_conflict",
    ):
        assert still_partial not in results.ADJUDICATED_ISSUE_CODES
    assert not results.ADJUDICATED_ISSUE_CODES & results.STATED_GAP_CODES
    source = _read("functions_document_analysis_results.py")
    assert "if not coverage_complete or unsettled_rejections or any(issue['code'] not in settled for issue in issues):" in source
    # An analysis with no public-values projection gives its findings where records were declared.
    saved = _read("functions_orchestration_analysis_results.py")
    assert 'elif "records" in (declared_outputs or ()):' in saved
    assert "declared_outputs=[" in _read("functions_orchestration_adapters.py")


def _plan(named, deck_requirement=True):
    requirement = {"tabular_requirement": {"mode": "overview", "document_ids": list(named)}}
    return {"steps": [
        {"step_id": "search", "capability_id": "document_search", "arguments": {"document_ids": ["sheet-1"]}},
        {"step_id": "report", "capability_id": "compose",
         "inputs": {"excerpts": {"binding": {"step_id": "search", "output_name": "prepared"}}},
         "outputs": [{"name": "report", "kind": "markdown-v1"}], "arguments": dict(requirement)},
        {"step_id": "deck", "capability_id": "compose",
         "inputs": {"report": {"binding": {"step_id": "report", "output_name": "report"}}},
         "outputs": [{"name": "deck", "kind": "structured-v1"}],
         "arguments": dict(requirement) if deck_requirement else {}},
    ]}


def test_a_step_that_reads_only_a_composed_result_declares_no_tabular_requirement():
    schema = importlib.import_module("functions_orchestration_schema")
    plan = _plan(["sheet-1"])
    by_id = {step["step_id"]: step for step in plan["steps"]}
    # The report reads the search; the deck reads the report and nothing behind it.
    assert [producer["step_id"] for producer, _ in schema._tabular_upstream_producers(by_id["report"], by_id)] == ["search"]
    assert [producer["step_id"] for producer, _ in schema._tabular_upstream_producers(by_id["deck"], by_id)] == ["report"]
    derived_plan, derived = schema.derive_plan_defaults(plan)
    assert "tabular_requirement_sources" in derived
    steps = {step["step_id"]: step for step in derived_plan["steps"]}
    assert "tabular_requirement" not in steps["deck"]["arguments"]
    assert steps["report"]["arguments"]["tabular_requirement"]["document_ids"] == ["sheet-1"]
    # A deck that declares none is left alone.
    _, untouched = schema.derive_plan_defaults(_plan(["sheet-1"], deck_requirement=False))
    assert "tabular_requirement_sources" not in untouched
    source = _read("functions_orchestration_schema.py")
    for count in ("named_document_count=", "upstream_document_count=", "named_and_read_count=",
                  "upstream_search_without_documents="):
        assert count in source
    composition = _read("functions_orchestration_composition.py")
    assert "'result_tabular_sources_incomplete', 'result_tabular_records_incomplete'," in composition
    assert "failure = build_failure('result_invalid', repeats_on_retry=True if code in (" in composition


def test_a_file_commit_starts_with_a_whole_lease():
    rendering = _read("functions_orchestration_rendering.py")
    commit = rendering[rendering.index("    def _commit(self, claim):"):]
    commit = commit[:commit.index("    def _verify_rendered(")]
    assert commit.index('self._check_claim(claim, "commit")') < commit.index("self.store.renew(claim)") < commit.index(
        "self.store.commit(",
    )


def test_the_log_keeps_the_server_codes_added_for_the_last_run(monkeypatch, caplog):
    telemetry = importlib.import_module("functions_appinsights")
    logger = logging.getLogger("test.run9.codes")
    monkeypatch.setattr(telemetry, "get_appinsights_logger", lambda: logger)
    monkeypatch.setattr(telemetry, "_load_logging_settings", lambda: {})
    with caplog.at_level(logging.INFO, logger=logger.name):
        telemetry.log_event("[ORCHESTRATION] The model refused a reply.", level=logging.WARNING, extra={
            "stage": "tabular_program_lowering", "refusal_kind": "content_filter",
            "filtered_categories": "violence", "review_outcome": "accepted", "release_outcome": "released",
            "checkpoint_stage": "checkpoint_binding", "message_role": "assistant",
        })
    (record,) = [item for item in caplog.records if getattr(item, "sc_message", "").endswith("refused a reply.")]
    assert (record.sc_refusal_kind, record.sc_filtered_categories) == ("content_filter", "violence")
    assert (record.sc_review_outcome, record.sc_release_outcome) == ("accepted", "released")
    assert (record.sc_checkpoint_stage, record.sc_message_role) == ("checkpoint_binding", "assistant")


def test_a_calculations_author_is_given_the_programs_accepted_earlier(monkeypatch):
    native = importlib.import_module("functions_orchestration_native_results")
    checkpoints = importlib.import_module("functions_orchestration_checkpoints")
    accepted = join_spec()
    step_arguments = {"native_operation": "relate", "document_ids": ["sales", "catalog"], "question": "Earlier question."}
    runs = [
        {"id": "run-1", "turn_id": "turn-1", "status": "completed", "plan": {"steps": [
            {"step_id": "calculate", "capability_id": "tabular_analyze", "arguments": step_arguments},
        ]}},
        # Another set of sources, a failed run, and this turn's own run are left out.
        {"id": "run-2", "turn_id": "turn-2", "status": "completed", "plan": {"steps": [
            {"step_id": "calculate", "capability_id": "tabular_analyze",
             "arguments": {**step_arguments, "document_ids": ["other"]}},
        ]}},
        {"id": "run-3", "turn_id": "turn-3", "status": "failed", "plan": {"steps": [
            {"step_id": "calculate", "capability_id": "tabular_analyze", "arguments": step_arguments},
        ]}},
        {"id": "run-now", "turn_id": "turn-now", "status": "completed", "plan": {"steps": [
            {"step_id": "calculate", "capability_id": "tabular_analyze", "arguments": step_arguments},
        ]}},
    ]
    read = []

    class Store:
        container, authorize = object(), staticmethod(lambda: True)

        def __init__(self, container=None, **identity):
            self.identity = identity

        def read_authoring_record(self, step_id):
            read.append((self.identity["run_id"], step_id))
            return {"phase": "retained", "program": accepted, "calls_used": 2}

    monkeypatch.setitem(sys.modules, "functions_orchestration_runs", types.SimpleNamespace(
        list_conversation_runs=lambda conversation_id, user_id, limit=10: runs,
    ))
    monkeypatch.setattr(checkpoints, "CheckpointStore", Store)
    monkeypatch.setattr(native, "log_event", lambda *args, **kwargs: None)
    context = types.SimpleNamespace(conversation_id="conversation-1", run_id="run-now", turn_id="turn-now")
    arguments = {"document_ids": ["catalog", "sales"]}
    # 0.261.540: the program is given in this turn's dataset names and order.
    prepared = [
        {"document_id": "catalog", "alias": "catalog", "headers": ["sku", "price"]},
        {"document_id": "sales", "alias": "sales", "headers": ["code", "quantity"]},
    ]
    found = native._established_programs(context, Store(), {"step_id": "calculate"}, arguments, "owner", prepared)
    assert [item["question"] for item in found] == ["Earlier question."]
    assert [item["alias"] for item in found[0]["program"]["datasets"]] == ["catalog", "sales"]
    assert found[0]["program"]["steps"][0]["on"] == accepted["steps"][0]["on"]
    assert read == [("run-1", "calculate")]
    # Nothing to read from, or a store that cannot be read, gives none and never fails the step.
    assert native._established_programs(
        context, Store(), {"step_id": "calculate"}, {"document_ids": []}, "owner", prepared,
    ) == []
    monkeypatch.setitem(sys.modules, "functions_orchestration_runs", types.SimpleNamespace(
        list_conversation_runs=lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("storage")),
    ))
    assert native._established_programs(
        context, Store(), {"step_id": "calculate"}, arguments, "owner", prepared,
    ) == []

    prompt = json.loads(native._prepared_program_prompt(
        "Now by month.", {"version": "tabular-calculation-context-v1"}, {"type": "object"}, established=found,
    ))
    assert prompt["established_programs"] == found and "established_programs" in prompt["instructions"]
    plain = json.loads(native._prepared_program_prompt(
        "Now by month.", {"version": "tabular-calculation-context-v1"}, {"type": "object"},
    ))
    assert "established_programs" not in plain and "established_programs" not in plain["instructions"]


def test_the_plan_card_hides_its_approval_controls_once_the_server_started_the_run():
    card = _read("..", "v2_ui", "src", "components", "chat", "OrchestrationPlanCard.tsx")
    assert "return status === 'planning' || status === 'running';" in card
    guard = card.index("if (serverIsStartingRun && !awaitingApproval && !held && !plan.requires_fresh_review")
    assert card.index("const serverIsStartingRun") < guard < card.index("held || continuedAutomatically ? 'Run' : 'Approve'")


def _totals(output_nullable=True):
    return {
        "version": "tabular-relate-v1",
        "datasets": [{"alias": "sales", "document_id": "sales"}],
        "steps": [{
            "id": "totals", "op": "aggregate", "input": "sales",
            "by": [{"name": "region", "column": "sales.region"}],
            "measures": [{"name": "total", "operation": "sum", "column": "sales.amount"}],
        }],
        "result": "totals",
        "output": transform(
            field("region", "totals.region"),
            field("total", "totals.total", value_type="number", nullable=output_nullable),
        ),
    }


def test_an_empty_cell_is_no_value_in_every_program_and_is_counted():
    priced = join_spec()
    priced["steps"][1]["transform"]["fields"][0].update(type="number", nullable=True)
    priced["output"] = transform(
        field("code", "sales.code"), field("amount", "priced.amount", value_type="number", nullable=True),
    )
    result = run(priced, {
        "sales": b"code,quantity\n007,3\n008,\n", "catalog": b"sku,price\n007,0.10\n008,0.20\n",
    })
    # Arithmetic on no value gives no value, and the step says in how many rows.
    assert result["records"] == [{"code": "007", "amount": 0.3}, {"code": "008", "amount": None}]
    assert result["coverage"]["steps"][1]["empty_values"] == [{"field": "amount", "rows": 1, "of": 2}]

    totals = run(_totals(), {"sales": b"region,amount\nwest,4\nwest,\nwest,6\neast,\neast,\n"})
    # A sum leaves an empty cell out; over cells that are all empty it is no value, not zero.
    assert totals["records"] == [{"region": "west", "total": 10}, {"region": "east", "total": None}]
    assert totals["coverage"]["steps"][0]["empty_values"] == [{"measure": "total", "rows": 3, "of": 5}]
    # A field declared non-nullable still refuses no value, and the finding names it. From
    # 1.0.55 it also counts the records without a value, for the author to correct.
    with pytest.raises(TabularRelationalError) as refused:
        run(_totals(output_nullable=False), {"sales": b"region,amount\neast,\n"})
    assert (refused.value.code, refused.value.detail["check"]) == ("relational_output_null", "output_nullable")
    assert refused.value.feedback["fields_declared_nullable_false_that_hold_no_value"] == [
        {"field": "total", "records_without_a_value": 1, "records": 1, "columns_the_field_reads": ["totals.total"]},
    ]

    # A comparison with a declared type against no value is false. A saved transformation,
    # which has no coverage to report it in, keeps its error.
    larger = transform(field("large", expression={
        "op": "gt", "left": {"source": "amount"}, "right": 10, "value_type": "number",
    }, value_type="boolean"))
    notes = {}
    assert evaluate_tabular_transformation_row(larger, {"amount": " "}, notes, empty_is_no_value=True) == {"large": False}
    assert notes == {"large": 1}
    with pytest.raises(TabularTransformationEvaluationError):
        evaluate_tabular_transformation_row(larger, {"amount": " "})
    profile = importlib.import_module("functions_orchestration_native_results")._result_profile(result)
    assert profile["rows_after_each_step"][1]["empty_values"] == [{"field": "amount", "rows": 1, "of": 2}]
    from functions_tabular_relational import RELATIONAL_EXPRESSION_GRAMMAR
    assert "An empty cell is no value, in every program alike." in RELATIONAL_EXPRESSION_GRAMMAR
    assert "Arithmetic on an empty or boolean operand fails" not in RELATIONAL_EXPRESSION_GRAMMAR


def test_a_columns_decimal_mark_is_read_from_the_whole_column_for_every_program():
    transformations = importlib.import_module("functions_tabular_transformations")
    kinds = dict.fromkeys(transformations.TABULAR_VALUE_KINDS, 0)
    reading = transformations.tabular_column_reading
    assert reading({**kinds, "numeric_text": 3, "comma_decimal_text": 2, "blank": 1}) == {
        "reads_as": "number", "decimal_mark": ",", "empty_cells": 1,
    }
    assert reading({**kinds, "number": 4, "numeric_text": 1}, point_only=1) == {"reads_as": "number"}
    # Cells only a comma can read beside cells only a point can read: no one convention reads it.
    assert reading({**kinds, "numeric_text": 1, "comma_decimal_text": 1}, point_only=1) == {"reads_as": "mixed"}
    assert reading({**kinds, "date_text": 2})["reads_as"] == "date"
    assert reading({**kinds, "text": 2, "date_text": 1})["reads_as"] == "text"
    assert reading({**kinds, "number": 2, "text": 1})["reads_as"] == "mixed"
    assert reading({**kinds, "blank": 3}) == {"reads_as": "empty", "empty_cells": 3}

    # No program declares the column: both get the comma reading, and the coverage says so.
    comma = b'region,amount\nwest,"1,5"\nwest,"2,25"\nwest,3\n'
    calculated = run(_totals(), {"sales": comma})
    assert calculated["records"] == [{"region": "west", "total": 6.75}]
    assert calculated["coverage"]["sources"][0]["comma_decimal_columns_read_from_the_table"] == ["amount"]
    # A column that no one convention reads is not read under either, and the finding says so.
    with pytest.raises(TabularTransformationEvaluationError) as mixed:
        run(_totals(), {"sales": b'region,amount\nwest,"1,5"\nwest,1.5\n'})
    assert mixed.value.detail["value_kind"] == "comma_decimal_text"

    # The author is shown the same reading, from the same function, in the preparation.
    merge = importlib.import_module("functions_tabular_merge")
    prepared = merge.prepare_tabular_source_context(
        merge.TabularMergeSource("sales", "source.csv", lambda: comma),
        {"alias": "sales", "document_id": "sales", "context_columns": [], "key_profiles": []},
    )
    by_column = {entry["column"]: entry for entry in prepared["column_values"]}
    assert (by_column["amount"]["reads_as"], by_column["amount"]["decimal_mark"]) == ("number", ",")
    assert by_column["region"]["reads_as"] == "text" and "decimal_mark" not in by_column["region"]


def test_the_planner_is_told_what_an_earlier_result_is_and_reading_it_reads_its_documents():
    services = importlib.import_module("functions_orchestration_services")
    schema = importlib.import_module("functions_orchestration_schema")
    contracts = importlib.import_module("functions_orchestration_result_contracts")
    first = {"plan": {"steps": [
        {"step_id": "calculate", "capability_id": "tabular_analyze", "title": "Sales by region",
         "arguments": {"question": "Total sales by region.", "document_ids": ["sales", "catalog"]}},
        {"step_id": "answer", "capability_id": "compose", "arguments": {},
         "inputs": {"rows": {"binding": {"step_id": "calculate", "output_name": "records"}}}},
    ]}}
    documents = services._result_source_documents(first, "answer", {})
    assert documents == ["sales", "catalog"]
    reference = types.SimpleNamespace(
        producer=types.SimpleNamespace(step_id="calculate", capability_id="tabular_analyze"),
        output_name="records", item_count=4, columns=(
            types.SimpleNamespace(name="region", value_type="string"),
            types.SimpleNamespace(name="total", value_type="number"),
        ),
    )
    assert services._result_detail(first, reference, ["sales", "catalog"]) == {
        "produced_by": "tabular_analyze", "output_name": "records", "item_count": 4,
        "document_ids": ["sales", "catalog"], "step_title": "Sales by region",
        "question": "Total sales by region.",
        "columns": [{"name": "region", "type": "string"}, {"name": "total", "type": "number"}],
    }
    # A later run that read that answer was made from the same documents.
    saved = {"producer": "earlier", "output_name": "answer"}
    later = {"result_aliases": {"saved_a": saved}, "plan": {"steps": [
        {"step_id": "deck", "capability_id": "compose", "arguments": {},
         "inputs": {"answer": {"binding": {"existing_result": "saved_a"}}}},
    ]}}
    earlier = {contracts.canonical_digest(saved): ["sales", "catalog"]}
    assert services._result_source_documents(later, "deck", earlier) == ["sales", "catalog"]

    plan = {"steps": [{
        "step_id": "answer", "capability_id": "compose", "enabled": True,
        "arguments": {"tabular_requirement": {"mode": "overview", "document_ids": ["sales"]}},
        "inputs": {"rows": {"binding": {"existing_result": "saved_a", "step_id": None, "output_name": None}}},
        "outputs": [{"name": "answer", "kind": "markdown-v1"}],
    }]}
    seeds = {"document_ids": ["sales", "catalog"]}
    assert schema.effective_plan_document_ids(plan, seeds) == []
    assert schema.effective_plan_document_ids(plan, seeds, {"saved_a": ["sales", "catalog"]}) == ["sales", "catalog"]
    # A plan that reads the earlier calculation is not told it left its sources unread.
    schema.validate_plan_requirements(deepcopy(plan), seeds, result_documents={"saved_a": ["sales", "catalog"]})
    with pytest.raises(schema.PlanValidationError) as unread:
        schema.validate_plan_requirements(deepcopy(plan), seeds)
    assert unread.value.rule == "selected_documents_missing"
    # It reads no table itself, so it declares nothing about tables.
    derived_plan, derived = schema.derive_plan_defaults(deepcopy(plan))
    assert "tabular_requirement_sources" in derived
    assert "tabular_requirement" not in derived_plan["steps"][0]["arguments"]

    planner = _read("functions_orchestration_planner.py")
    assert "result_details = context.pop('retained_result_details', None)" in planner
    assert "retained_results lists those aliases" in planner
    assert "result_documents=result_documents," in planner
    route = _read("route_backend_orchestration.py")
    # Passed on the one planning path. The second path, which restored earlier sources, was
    # removed in 1.0.193: a turn that states no sources now reads the chat's stated ones
    # before planning.
    assert route.count("context['retained_result_details'] = retained.get('details') or {}") == 1
    assert route.count("context['retained_result_documents'] = retained.get('documents') or {}") == 1
    assert "result_documents = context.pop('retained_result_documents', None)" in planner
    # What the planner is shown is bounded, the newest results first, and says what is left out.
    many = {
        f"saved_{index:02d}": {
            "produced_by": "tabular_analyze", "output_name": "records", "item_count": index,
            "document_ids": [], "question": "q" * 600,
        } for index in range(60)
    }
    bounded = services._bounded_result_details(many)
    assert list(bounded) == list(many)
    assert bounded["saved_59"] == many["saved_59"]
    assert bounded["saved_00"] == {
        "produced_by": "tabular_analyze", "output_name": "records", "item_count": 0,
        "details_not_listed": True,
    }
    assert len(contracts.canonical_bytes({
        alias: detail for alias, detail in bounded.items() if "details_not_listed" not in detail
    })) <= services.RESULT_DETAILS_MAX_BYTES + 60 * 16
    # A search that names no document read the sources selected for its turn.
    searched = {"seeds": {"document_ids": ["memo"]}, "plan": {"steps": [
        {"step_id": "search", "capability_id": "document_search", "arguments": {}},
    ]}}
    assert services._result_source_documents(searched, "search", {}) == ["memo"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
