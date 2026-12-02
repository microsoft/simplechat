#!/usr/bin/env python3
# test_orchestration_run9_findings.py
"""
Functional test for the findings of the fifth test run (build 0.261.514).
Version: 0.261.523
Implemented in: 0.261.523

This test ensures that an evaluation finding names the field, the columns it reads and the rows
it refused; that an empty cell in a number field that may be empty is no value, not an error;
that findings the evidence check left out do not make a document analysis partial; that a step
which reads only a composed result declares no tabular requirement; that a file commit starts
with a whole lease; that the log keeps the server codes added with 0.261.514; that a
calculation's author is given the programs accepted earlier in the conversation; and that the
plan card hides its approval controls once the server has started the run.
"""

import importlib
import json
import logging
import os
import sys
import types

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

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
        "sales": b"code,quantity\n007,3\n008,\n009,\n", "catalog": b"sku,price\n007,0.10\n008,0.20\n009,0.30\n",
    }
    with pytest.raises(TabularTransformationEvaluationError) as error:
        run(join_spec(), sources)
    # Two of the three rows have no quantity: the author is told both numbers.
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
    assert results.ADJUDICATED_ISSUE_CODES >= {
        "unmatched_evidence", "missing_evidence", "invalid_evidence_reference", "invalid_identity",
    }
    # A disagreement between source windows and a source that was not read are not adjudication.
    for still_partial in ("conflicting_values", "incomplete_source", "no_source_windows", "candidate_replay_conflict"):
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
    found = native._established_programs(context, Store(), {"step_id": "calculate"}, arguments, "owner")
    assert found == [{"question": "Earlier question.", "program": accepted}]
    assert read == [("run-1", "calculate")]
    # Nothing to read from, or a store that cannot be read, gives none and never fails the step.
    assert native._established_programs(context, Store(), {"step_id": "calculate"}, {"document_ids": []}, "owner") == []
    monkeypatch.setitem(sys.modules, "functions_orchestration_runs", types.SimpleNamespace(
        list_conversation_runs=lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("storage")),
    ))
    assert native._established_programs(context, Store(), {"step_id": "calculate"}, arguments, "owner") == []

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
    assert card.index("const serverIsStartingRun") < guard < card.index("held ? 'Run' : 'Approve'")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
