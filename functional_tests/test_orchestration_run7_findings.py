#!/usr/bin/env python3
# test_orchestration_run7_findings.py
"""
Functional test for the 30 November 2026 third-run findings.
Version: 1.0.191
Implemented in: 0.261.509; image tokens kept under the claim check in 1.0.8

This test ensures that each finding the third run lost a turn to now reaches the author that
can correct it: a join whose rows do not all match says which side and how many, a program
whose result leaves a dataset unread names the dataset, the author of a calculation is given
every finding its step has produced, the answer check reads a chart token as its author wrote
it, rows bound to Word comments are told the rule they broke, a plan that names a result it
was not offered is told which, and a file render refused for its content is not run again
unchanged.
"""

import importlib
import json
import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from functions_tabular_relational import (  # noqa: E402
    TabularRelationalError, native_error_diagnostics, normalize_relational_spec,
)
from test_tabular_relational_calculations import field, join_spec, run, transform  # noqa: E402


def _read(*parts):
    with open(os.path.join(*parts), encoding="utf-8") as handle:
        return handle.read()


def _matched_only(**step):
    spec = join_spec()
    spec["steps"] = [{**spec["steps"][0], **step}]
    spec["result"] = "matched"
    spec["output"] = transform(field("code", "sales.code", nullable=True))
    return spec


def test_a_join_that_must_match_says_which_side_and_how_many_rows_do_not():
    native = importlib.import_module("functions_orchestration_native_results")
    sources = {"sales": b"code,note\n001,a\n002,b\n004,c\n", "catalog": b"sku,price\n001,1\n003,2\n"}
    with pytest.raises(TabularRelationalError) as error:
        run(_matched_only(unmatched="error"), sources)
    assert error.value.code == "relational_match_missing"
    # Every row is counted before the finding is raised, not only the first.
    assert error.value.detail["check"] == "left_unmatched"
    assert (error.value.detail["missing_count"], error.value.detail["value_count"]) == (2, 3)
    assert error.value.feedback["rows_without_a_match"] == {"side": "left", "count": 2}
    assert error.value.feedback["left_key_columns"] == ["sales.code"]
    assert error.value.feedback["right_key_columns"] == ["catalog.sku"]
    # It is a finding its author is given, and the log holds counts only.
    correction = native._safe_program_correction(error.value)
    assert correction["category"] == "relational_match_missing" and correction["feedback"]
    assert native._saved_correction_admissible(correction)
    logged = native_error_diagnostics(error.value)
    assert logged["native_missing_count"] == 2 and "sales.code" not in json.dumps(logged)

    with pytest.raises(TabularRelationalError) as right:
        run(_matched_only(unmatched="error", how="full"), {
            "sales": b"code,note\n001,a\n", "catalog": b"sku,price\n001,1\n003,2\n",
        })
    assert right.value.detail["check"] == "right_unmatched"
    assert right.value.feedback["rows_without_a_match"] == {"side": "right", "count": 1}
    # A join that allows unmatched rows is unchanged.
    assert len(run(_matched_only(), sources)["records"]) == 3


def test_a_result_that_leaves_a_dataset_unread_names_it():
    native = importlib.import_module("functions_orchestration_native_results")
    spec = join_spec()
    spec["datasets"].append({"alias": "rates", "document_id": "rates"})
    spec["datasets"].append({"alias": "budget", "document_id": "budget"})
    spec["steps"].append({
        "id": "kept_rates", "op": "filter", "input": "rates",
        "predicate": {"op": "gt", "left": {"source": "rates.rate"}, "right": {"value": "0"}, "value_type": "number"},
    })
    with pytest.raises(TabularRelationalError) as error:
        normalize_relational_spec(spec)
    assert error.value.code == "relational_source_unused"
    feedback = error.value.feedback
    assert feedback["datasets_the_result_does_not_read"] == ["rates", "budget"]
    assert feedback["datasets_the_result_reads"] == ["sales", "catalog"]
    assert feedback["steps_reading_an_unread_dataset"] == ["kept_rates"]
    assert feedback["positions_of_datasets_not_read"] == [2, 3]
    # Two different omissions are two different findings, so the second is not "told twice".
    first = native._safe_program_correction(error.value)
    spec["datasets"].pop()
    with pytest.raises(TabularRelationalError) as other:
        normalize_relational_spec(spec)
    second = native._safe_program_correction(other.value)
    assert native._finding_identity(first) != native._finding_identity(second)
    # The log says which planned documents, by position, and never the author's names.
    assert native._unread_dataset_positions(first) == {"unread_dataset_positions": "2,3"}
    assert "rates" not in json.dumps(native_error_diagnostics(error.value))


def test_the_author_of_a_calculation_is_given_every_finding_of_its_step():
    native = importlib.import_module("functions_orchestration_native_results")
    checkpoints = importlib.import_module("functions_orchestration_checkpoints")
    unread = {
        "category": "relational_source_unused", "check": "result_sources", "step_index": 0,
        "feedback": {"datasets_the_result_does_not_read": ["rates"]},
    }
    cardinality = {
        "category": "relational_match_ambiguous", "check": "left_reuse", "step_index": 4,
        "location": {"role": "join_left_cardinality"},
    }
    cut = {"category": "generation_incomplete", "check": "complete_generation", "step_index": 0}
    told = [native._told(unread), native._told(cut), native._told(cardinality)]
    # A position named a step of a program the author no longer has, so it is not kept.
    assert all("step_index" not in item and "program" not in item for item in told)
    earlier = native._earlier_findings(told, {**cardinality, "program": {"steps": []}})
    assert earlier == [native._told(unread)]
    prompt = json.loads(native._prepared_program_prompt(
        "question", {"sources": []}, {"type": "object"},
        correction={**cardinality, "program": {"steps": []}}, earlier=earlier,
    ))
    assert prompt["earlier_rejections"] == [native._told(unread)]
    assert "earlier_rejections" in prompt["instructions"]
    # Nothing is added to a first call or to a correction with no earlier finding.
    first = json.loads(native._prepared_program_prompt("question", {"sources": []}, {"type": "object"}))
    alone = json.loads(native._prepared_program_prompt(
        "question", {"sources": []}, {"type": "object"}, correction={**unread, "program": {}}, earlier=[],
    ))
    assert "earlier_rejections" not in first and "earlier_rejections" not in alone
    assert "earlier_rejections" not in alone["instructions"]

    validate = lambda state: checkpoints.CheckpointStore._validate_lowering_state(None, state)
    state = {
        "version": "tabular-program-lowering-v1", "phase": "call_reserved", "calls_used": 1,
        "completion_contract_version": "harness-stop-v1", "completion_confirmed": False,
    }
    validate({**state, "told": told})
    for refused in ([{"check": "result_sources"}], [{**native._told(unread), "program": {}}], "told", [told[0]] * 101):
        with pytest.raises(checkpoints.CheckpointError):
            validate({**state, "told": refused})


def test_the_answer_check_reads_a_chart_token_as_its_author_wrote_it():
    visuals = importlib.import_module("functions_orchestration_visuals")
    chart = {"chart_id": "14c0fe413eac", "chart_markdown": "```simplechart\n{\"chartId\":\"14c0fe413eac\"}\n```"}
    written = "Voltage fell below the warning line.\n\n[[chart:14c0fe413eac]]\n\nFive samples were low."
    placed = visuals.place_chart_blocks(written, [chart])
    # What the check was reading on 0.261.508: the chart in place of the token it looks for.
    assert "[[chart:14c0fe413eac]]" not in placed and chart["chart_markdown"] in placed
    # Placing twice changes nothing, so the delivered answer is placed once after the check.
    assert visuals.place_chart_blocks(placed, [chart]) == placed

    source = _read(str(APP_ROOT), "functions_orchestration_composition.py")
    begin = source.index("def normalized_candidate(candidate):")
    # From 1.0.8 the same call also keeps an image token where it was written, under the claim
    # check (loop proposal, item 51), the only check from 1.0.191.
    assert "prepared_values(candidate, placed=False, images_placed=False)" in source[begin:begin + 400]
    assert "if placed and charts and len(markdown_names) == 1" in source
    # The delivered values are still placed: every other call uses the default.
    assert source.count("prepared_values(response)") >= 3


def test_rows_bound_to_word_comments_are_told_the_rule_they_broke():
    excel = importlib.import_module("functions_orchestration_excel")
    composition = importlib.import_module("functions_orchestration_composition")
    contracts = importlib.import_module("functions_orchestration_result_contracts")
    comment = json.dumps({"word_annotation": {"id": "7", "author": "A", "date": "2026-11-01", "replies": []}})
    prepared = {
        "version": "orchestration-gathered-content-v1", "capability_id": "document_search",
        "content_scope": "native_document_annotations",
        "coverage": {"native_inspection": [{
            "document_id": "doc-1", "format": "docx", "section": "comments",
            "execution_mode": "native_inspection", "inventory_complete": True, "total_records": 1,
        }]},
        "search_results": [{"document_id": "doc-1", "chunk_text": comment}],
    }
    with pytest.raises(excel.DispositionRowError) as missing:
        excel.project_word_comment_provenance([{"disposition": "Supported"}], prepared, {"doc-1"})
    assert "comment_thread_id" in str(missing.value)
    with pytest.raises(excel.DispositionRowError) as uncovered:
        excel.project_word_comment_provenance([], prepared, {"doc-1"})
    assert "0 of the 1 root comments" in str(uncovered.value)
    # A fault in the comment input is not the rows' author's to correct.
    with pytest.raises(ValueError) as invalid:
        excel.project_word_comment_provenance([], {**prepared, "coverage": {}}, {"doc-1"})
    assert not isinstance(invalid.value, excel.DispositionRowError)

    outputs = [{"name": "rows", "kind": "records-v1", "columns": [{"name": "comment_thread_id", "value_type": "string"}]}]
    error = contracts.ResultContractError("result_annotation_provenance_invalid")
    # Without the rule there is nothing to tell the author, as before.
    assert composition._compose_correction(error, outputs) is None
    error.reason, error.output_name = str(missing.value), "rows"
    told = composition._compose_correction(error, outputs)
    assert 'output "rows"' in told and "comment_thread_id" in told and "Reply again" in told


def test_a_plan_that_names_a_result_it_was_not_offered_is_told_which():
    contracts = importlib.import_module("functions_orchestration_result_contracts")
    planner_source = _read(str(APP_ROOT), "functions_orchestration_planner.py")
    schema_source = _read(str(APP_ROOT), "functions_orchestration_schema.py")
    steps = [contracts.StepBindings("write_csv", True, (contracts.OutputSpec("rows", "records-v1"),), (
        contracts.InputSpec("exceptions", contracts.InputBinding(existing_result="reconciliation_rows"), ("records-v1",)),
    ))]
    with pytest.raises(contracts.ResultContractError) as error:
        contracts.validate_input_bindings(steps, existing_results={})
    assert (error.value.code, error.value.rule) == ("result_reference_untrusted", "existing_result_unknown")
    assert error.value.feedback == {
        "step_id": "write_csv", "input": "exceptions",
        "existing_result_named": "reconciliation_rows", "existing_results_offered": [],
    }
    assert "reconciliation_rows" not in json.dumps(error.value.diagnostics)
    # From 1.0.158 every refusal of the planner's own plan is returned unless it is on the closed list.
    planner = importlib.import_module("functions_orchestration_planner")
    assert planner.plan_refusal_correctable("result_reference_untrusted", "existing_result_unknown")
    assert "plan_refusal_correctable(code, rule)" in planner_source
    assert "feedback=getattr(exc, 'feedback', None)," in schema_source


def test_a_render_refused_for_its_content_is_not_run_again_unchanged():
    schema = importlib.import_module("functions_orchestration_schema")
    rendering_source = _read(str(APP_ROOT), "functions_orchestration_rendering.py")
    executor_source = _read(str(APP_ROOT), "functions_orchestration_executor.py")
    failure = schema.build_failure("step_failed")
    assert schema.failure_repeats_on_retry(failure) is False
    failure["repeats_on_retry"] = True
    # The statement survives the copy a saved step keeps.
    assert schema.safe_failure(failure)["repeats_on_retry"] is True
    # The person's own retry stays available; only the server's own next attempt is withheld.
    assert schema.failure_repeats_on_retry(schema.safe_failure(failure)) is False
    progress = importlib.import_module("functions_orchestration_progress")
    record = {"status": "failed", "attempt_index": 1, "plan": {"steps": []}, "execution_steps": [
        {"step_id": "pdf", "status": "failed", "failure": schema.safe_failure(failure)},
    ]}
    recovery = {"eligible": True, "requires_confirmation": False, "retry_step_ids": ["pdf"]}
    on = {"enable_chat_orchestration_reactive_loop": True}
    assert progress.automatic_continuation(record, recovery, on) == (None, "repeats")
    record["execution_steps"][0]["failure"] = schema.build_failure("step_failed")
    decision, reason = progress.automatic_continuation(record, recovery, on)
    assert reason is None and decision["recovery"] == "continue_attempt"
    assert "repeats_on_retry" not in schema.safe_failure({"code": "step_failed", "repeats_on_retry": "yes"})
    scope = {}
    begin = rendering_source.index("_CONTENT_REFUSAL_CODES = frozenset({")
    exec(rendering_source[begin:rendering_source.index("_OFFICE_ERROR_CODE_MAP = {")], scope)  # noqa: S102
    refuses = scope["render_refuses_content"]
    assert refuses("layout_overflow") and refuses("invalid_data")
    # A failure that another attempt can outlast keeps its next attempt.
    assert not refuses("render_io") and not refuses("source_unavailable") and not refuses(None)
    assert "rendering.render_refuses_content(code)" in executor_source


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
