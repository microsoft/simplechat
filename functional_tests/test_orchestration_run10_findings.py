#!/usr/bin/env python3
# test_orchestration_run10_findings.py
"""
Functional test for the findings of the sixth test run (build 0.261.524).
Version: 0.261.540
Implemented in: 0.261.540

This test ensures that a program accepted earlier in a conversation is given to a later
author in that turn's dataset names, also when it read only some of the turn's sources; that
a program whose dataset names differ from the preparation is told so instead of ending its
step; that a plan rule accepts an input produced by a comments reader in an earlier turn and
names the condition an input fails; that a join's effective date, a running total's order
and an allocation's keys read a date and an empty cell as every expression does, and state a
whole column in one finding; that a finding which does not state a required field is kept
with no value; that a report which does not fit a portrait PDF page is laid out with more
room; that a step which returns failed carries its cause to the log; that the log keeps the
answer check's codes; and that every deployer turns on HTTP/2.
"""

import importlib
import io
import logging
import os
import sys
import types

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from functions_tabular_relational import (  # noqa: E402
    TabularRelationalError, calculate_relational_sources, normalize_relational_spec,
)
from functions_tabular_merge import TabularMergeLimits  # noqa: E402
from test_tabular_relational_calculations import field, join_spec, run, transform  # noqa: E402

REPOSITORY = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PREPARED = [
    {"document_id": "catalog", "alias": "price_list", "headers": ["sku", "price"]},
    {"document_id": "sales", "alias": "orders", "headers": ["code", "quantity"]},
    {"document_id": "vendors", "alias": "vendors", "headers": ["vendor"]},
]


def _read(*parts):
    with io.open(os.path.join(REPOSITORY, *parts), encoding="utf-8") as handle:
        return handle.read()


def test_an_earlier_program_is_restated_in_this_turns_dataset_names():
    native = importlib.import_module("functions_orchestration_native_results")
    earlier = join_spec()
    # A literal that happens to equal a dataset's old name is a value, not a table reference.
    earlier["steps"][1]["transform"]["fields"].append(field("origin", expression={"value": "sales"}))
    restated = native._program_in_these_names(earlier, PREPARED)
    assert [(item["alias"], item["document_id"]) for item in restated["datasets"]] == [
        ("price_list", "catalog"), ("orders", "sales"),
    ]
    join = restated["steps"][0]
    assert (join["left"], join["right"]) == ("orders", "price_list")
    assert join["on"] == [{"left": "orders.code", "right": "price_list.sku"}]
    derived = restated["steps"][1]["transform"]["fields"]
    assert derived[0]["expression"]["left"] == {"source": "orders.quantity"}
    assert derived[1]["expression"] == {"value": "sales"}
    assert restated["output"]["fields"][0]["expression"] == {"source": "orders.code"}
    # It passes this turn's own checks, over the sources it reads, in this turn's order.
    normalize_relational_spec(restated, ["catalog", "sales"])
    assert earlier["datasets"][0]["alias"] == "sales"
    # A program over a document this turn did not prepare cannot be restated.
    assert native._program_in_these_names(earlier, PREPARED[:1]) is None


def test_an_author_is_given_earlier_programs_over_some_of_its_sources(monkeypatch):
    native = importlib.import_module("functions_orchestration_native_results")
    checkpoints = importlib.import_module("functions_orchestration_checkpoints")
    arguments = {"native_operation": "relate", "document_ids": ["sales", "catalog"], "question": "Earlier."}
    runs = [
        {"id": "run-1", "turn_id": "turn-1", "status": "completed", "plan": {"steps": [
            {"step_id": "calculate", "capability_id": "tabular_analyze", "arguments": arguments},
        ]}},
        # A program over a source this turn does not read is left out.
        {"id": "run-2", "turn_id": "turn-2", "status": "completed", "plan": {"steps": [
            {"step_id": "calculate", "capability_id": "tabular_analyze",
             "arguments": {**arguments, "document_ids": ["sales", "other"]}},
        ]}},
    ]

    class Store:
        container, authorize = object(), staticmethod(lambda: True)

        def __init__(self, container=None, **identity):
            self.identity = identity

        def read_authoring_record(self, step_id):
            return {"phase": "retained", "program": join_spec(), "calls_used": 1}

    logged = []
    monkeypatch.setitem(sys.modules, "functions_orchestration_runs", types.SimpleNamespace(
        list_conversation_runs=lambda conversation_id, user_id, limit=10: runs,
    ))
    monkeypatch.setattr(checkpoints, "CheckpointStore", Store)
    monkeypatch.setattr(native, "log_event", lambda message, **kwargs: logged.append((message, kwargs.get("extra"))))
    context = types.SimpleNamespace(conversation_id="conversation-1", run_id="run-now", turn_id="turn-now")
    found = native._established_programs(
        context, Store(), {"step_id": "calculate"},
        {"document_ids": ["catalog", "sales", "vendors"]}, "owner", PREPARED,
    )
    assert len(found) == 1 and found[0]["question"] == "Earlier."
    assert [item["alias"] for item in found[0]["program"]["datasets"]] == ["price_list", "orders"]
    assert logged[-1][1]["established_program_count"] == 1
    # Without this turn's preparation nothing can be restated, and the step is not failed for it.
    assert native._established_programs(
        context, Store(), {"step_id": "calculate"}, {"document_ids": ["catalog", "sales"]}, "owner",
    ) == []
    assert logged[-1][1]["established_program_left_out_count"] == 1


def test_a_program_that_names_a_dataset_differently_is_told_the_names():
    native = importlib.import_module("functions_orchestration_native_results")
    with pytest.raises(TabularRelationalError) as error:
        calculate_relational_sources(
            join_spec(), {"orders": lambda: None, "catalog": lambda: None}, limits=TabularMergeLimits(),
        )
    assert error.value.code == "relational_selection_invalid"
    assert error.value.detail == {"check": "dataset_names_mismatch", "missing_count": 1, "value_count": 2}
    assert error.value.feedback == {
        "dataset_names_prepared": ["catalog", "orders"], "dataset_names_in_the_program": ["sales", "catalog"],
    }
    correction = native._safe_program_correction(error.value)
    assert correction["check"] == "dataset_names_mismatch" and correction["feedback"] == error.value.feedback
    # Which documents a program reads is still the plan's.
    assert native._safe_program_correction(TabularRelationalError("relational_selection_invalid")) is None


def _provenance_plan(binding, allow_partial=False):
    return {"steps": [{
        "step_id": "disposition", "capability_id": "compose", "enabled": True,
        "arguments": {"annotation_provenance_input": "comments"},
        "inputs": {"comments": {"allow_partial": allow_partial, "binding": binding}},
        "outputs": [],
    }]}


def test_a_plan_rule_accepts_a_comments_reader_from_an_earlier_turn_and_names_what_fails():
    schema = importlib.import_module("functions_orchestration_schema")
    earlier = {"existing_result": "saved_comments", "step_id": None, "output_name": None}
    producers = {"saved_comments": {
        "capability_id": "document_search", "native_section": "comments", "output_name": "prepared",
        "complete": True,
    }}
    facts = schema.input_producer_facts({"binding": earlier}, {}, producers)
    assert facts["origin"] == "earlier_result" and facts["native_section"] == "comments"
    assert schema._annotation_provenance_problem({"allow_partial": False, "binding": earlier}, facts) is None
    schema._validate_tabular_composition_requirements(_provenance_plan(earlier), result_producers=producers)

    def refused(plan, result_producers=None):
        with pytest.raises(schema.PlanValidationError) as error:
            schema._validate_tabular_composition_requirements(plan, result_producers=result_producers)
        assert error.value.rule == "annotation_provenance_binding_invalid"
        assert error.value.feedback["input"] == {"output_name": "prepared", "allow_partial": False}
        assert error.value.diagnostics["binding_problem"] == error.value.feedback["problem"]
        return error.value.feedback["problem"]

    assert refused(_provenance_plan(earlier)) == "producer_not_found"
    assert refused(_provenance_plan(earlier, allow_partial=True), producers) == "allow_partial_not_false"
    for change, problem in (
        ({"capability_id": "document_analyze"}, "producer_not_document_search"),
        ({"native_section": "properties"}, "producer_not_a_comments_reader"),
        ({"output_name": "evidence"}, "output_not_prepared"),
        ({"complete": False}, "earlier_result_not_complete"),
    ):
        assert refused(_provenance_plan(earlier), {"saved_comments": {**producers["saved_comments"], **change}}) == problem
    # A reader in this plan is read the same way.
    reader = {
        "step_id": "read_comments", "capability_id": "document_search", "enabled": True,
        "arguments": {"native_section": "comments", "document_ids": ["memo"]}, "inputs": {}, "outputs": [],
    }
    plan = _provenance_plan({"existing_result": None, "step_id": "read_comments", "output_name": "prepared"})
    plan["steps"].insert(0, reader)
    schema._validate_tabular_composition_requirements(plan)
    # The documents behind the earlier result decide whether it is a Word comment inventory.
    services = _read("application", "single_app", "functions_orchestration_services.py")
    assert 'detail["native_section"] = arguments["native_section"][:40]' in services


def _effective_spec():
    spec = join_spec()
    spec["steps"][0]["on"] = [{"left": "sales.currency", "right": "catalog.currency"}]
    spec["steps"][0]["effective"] = {
        "value": "sales.date", "start": "catalog.start", "end": "catalog.end", "end_inclusive": True,
    }
    spec["steps"][1]["transform"] = transform(field("label", "sales.id"))
    spec["output"] = transform(field("id", "sales.id"), field("rate", "catalog.id", nullable=True))
    return spec


RATES = b"currency,start,end,id\nEUR,2026-03-01,2026-03-30,old\nEUR,2026-03-31,,new\n"


def test_a_joins_effective_date_reads_a_date_and_an_empty_cell_as_every_expression_does():
    result = run(_effective_spec(), {
        "sales": b"id,currency,date\nA,EUR,2026-03-01T09:30:00\nB,EUR,\nC,EUR,2026-03-31\n",
        "catalog": RATES,
    })
    # A date and time is read as its date. An empty date is no value: the row matches nothing.
    assert result["records"] == [
        {"id": "A", "rate": "old"}, {"id": "B", "rate": None}, {"id": "C", "rate": "new"},
    ]
    step = result["coverage"]["steps"][0]
    assert step["left_rows_with_an_empty_effective_date"] == 1 and step["unmatched_left_rows"] == 1
    assert step["empty_values"] == [{"field": "sales.date", "rows": 1, "of": 3}]
    # Cells that are not dates are one finding for the column, with their number and kinds.
    with pytest.raises(TabularRelationalError) as error:
        run(_effective_spec(), {
            "sales": b"id,currency,date\nA,EUR,soon\nB,EUR,\nC,EUR,12\nD,EUR,later\n", "catalog": RATES,
        })
    assert error.value.code == "relational_date_invalid"
    assert error.value.detail["check"] == "effective_value"
    assert (error.value.detail["unreadable_value_count"], error.value.detail["value_count"]) == (3, 4)
    assert error.value.feedback["column"] == "sales.date"
    assert error.value.feedback["rows_not_read_as_a_date"] == 3 and error.value.feedback["empty_cells"] == 1
    assert error.value.feedback["kinds_of_the_other_cells"] == {"numeric_text": 1, "text": 2}
    # An interval with no start is not one, and is stated for the whole column too.
    with pytest.raises(TabularRelationalError) as error:
        run(_effective_spec(), {
            "sales": b"id,currency,date\nA,EUR,2026-03-01\n",
            "catalog": b"currency,start,end,id\nEUR,,2026-03-30,old\nEUR,,,new\n",
        })
    assert error.value.detail["check"] == "effective_start"
    assert error.value.feedback["rows_not_read_as_a_date"] == 2
    assert error.value.feedback["empty_cells_are"] == "not allowed here"


def _running(order="cash.settlement_date"):
    return {
        "version": "tabular-relate-v2",
        "datasets": [{"alias": "cash", "document_id": "cash"}],
        "steps": [{
            "id": "running", "op": "cumulative_sum", "input": "cash",
            "partition_by": ["cash.contract"], "order_by": order,
            "value": "cash.amount", "include_when": {"value": True},
            "frame": "unbounded_preceding_through_date_peers",
        }],
        "result": "running",
        "output": transform(
            field("event", "cash.event_id"),
            field("value", "running.cumulative_value", nullable=True),
            field("status", "running.cumulative_status"),
        ),
    }


def test_a_running_total_orders_by_dates_as_read_and_states_a_whole_column():
    result = run(_running(), {"cash": (
        b"contract,event_id,settlement_date,amount\n"
        b"CA,E1,2026-09-07T08:00:00Z,10\nCA,E2,2026-09-07,5\nCA,E3,,1\nCA,E4,2026-09-08 17:45,-2\n"
    )})
    assert result["records"] == [
        {"event": "E1", "value": "15", "status": "complete"},
        {"event": "E2", "value": "15", "status": "complete"},
        {"event": "E3", "value": None, "status": "unknown_order"},
        {"event": "E4", "value": "13", "status": "complete"},
    ]
    with pytest.raises(TabularRelationalError) as error:
        run(_running(), {"cash": (
            b"contract,event_id,settlement_date,amount\nCA,E1,Q3,10\nCA,E2,2026-09-07,5\nCA,E3,Q4,1\n"
        )})
    assert error.value.detail["check"] == "cumulative_order"
    assert (error.value.detail["unreadable_value_count"], error.value.detail["value_count"]) == (2, 3)
    assert error.value.feedback["column"] == "cash.settlement_date"
    assert error.value.feedback["kinds_of_the_other_cells"] == {"text": 2}


def test_an_allocations_keys_are_stated_for_the_whole_column():
    relational = importlib.import_module("functions_tabular_relational")
    rows = [types.SimpleNamespace(values={"events.id": value}) for value in ("E1", "", None, True, "E5")]
    with pytest.raises(TabularRelationalError) as error:
        relational._require_column_keys(rows, "events.id", "event_key")
    assert error.value.code == "relational_key_invalid"
    assert error.value.detail == {
        "check": "event_key", "value_index": 1, "unreadable_value_count": 3, "value_count": 5,
    }
    assert error.value.feedback["empty_cells"] == 2
    assert error.value.feedback["kinds_of_the_other_cells"] == {"boolean": 1}
    relational._require_column_keys(rows[:1] + rows[4:], "events.id", "event_key")
    source = _read("application", "single_app", "functions_tabular_relational.py")
    assert '_require_column_keys(left.rows, step["event_key"], "event_key")' in source
    assert '_require_column_keys(right.rows, step["detail_key"], "detail_key")' in source


def test_a_schema_finding_logs_which_array_it_was():
    spec = join_spec()
    spec["steps"][0]["on"] = [{"left": "sales.code", "right": "catalog.sku"}] * 9
    with pytest.raises(TabularRelationalError) as error:
        normalize_relational_spec(spec)
    assert error.value.detail["schema_keyword"] == "maxitems"
    assert error.value.detail["schema_path"] == "steps_0_on"
    telemetry = _read("application", "single_app", "functions_appinsights.py")
    for key in ("nativeschemapath", "checkstatus", "deterministicstatus", "candidatevalidationcode"):
        assert f'"{key}"' in telemetry


def test_a_finding_that_does_not_state_a_required_field_is_kept_with_no_value(monkeypatch):
    results = importlib.import_module("functions_document_analysis_results")
    records = [
        {"record_id": "r1", "document_id": "d1", "source": {}, "evidence_refs": [], "values": {"lot": "042"}},
        {"record_id": "r2", "document_id": "d1", "source": {}, "evidence_refs": [],
         "values": {"lot": "024", "best_by": "2026-03-10"}},
    ]
    monkeypatch.setattr(results, "apply_analysis_calculations", lambda found, spec: {
        "accepted_records": found, "rejected_records": [], "issues": [],
    })
    monkeypatch.setattr(results, "_final_records", lambda result: records)
    result = {
        "analysis_validation": {
            "status": "valid", "issues": [], "limitations": [],
            "checks": [{"name": "requested_field_completeness", "status": "not_performed"}],
        },
        "analysis_diagnostics": {}, "authoritative_result": {"value": []},
    }
    results.apply_document_analysis_options(result, {
        "version": "analysis-options-v2", "mode": "reconciled_records", "required_fields": ["lot", "best_by"],
    })
    validation = result["analysis_validation"]
    assert result["authoritative_result"]["value"] == [
        {**records[0], "values": {"lot": "042", "best_by": None}}, records[1],
    ]
    assert (validation["status"], validation["finalized_record_count"], validation["rejected_record_count"]) == (
        "valid", 2, 0,
    )
    assert [(issue["code"], issue["record_id"], issue["field"]) for issue in validation["issues"]] == [
        ("analysis_required_field_not_stated", "r1", "best_by"),
    ]
    assert validation["checks"][0]["status"] == "failed"


def test_a_report_that_does_not_fit_a_portrait_page_is_laid_out_with_more_room():
    fitz = pytest.importorskip("fitz")
    renderers = importlib.import_module("functions_office_file_renderers")
    assert [paper for paper, _css in renderers.REPORT_PDF_LAYOUTS] == ["letter", "letter-l", "letter-l"]
    chosen = None
    for length in range(60, 200, 4):
        report = renderers.PreparedReport("Reference " + "W" * length + " is listed in full.")
        try:
            with renderers._render_prepared_pdf_layout(report, paper="letter"):
                continue
        except renderers.OfficeRenderError as error:
            assert error.code == "layout_overflow"
            chosen = report
            break
    assert chosen is not None
    with renderers.render_prepared_pdf(chosen) as output:
        with fitz.open(stream=output.file_content.read(), filetype="pdf") as document:
            page = document[0]
            assert page.rect.width > page.rect.height
            assert "listed in full" in page.get_text()
    # Content no layout holds is still refused, never clipped.
    with pytest.raises(renderers.OfficeRenderError) as error:
        renderers.render_prepared_pdf(renderers.PreparedReport("wide" * 400))
    assert error.value.code == "layout_overflow"


def test_a_step_that_returns_failed_carries_its_cause_to_the_log():
    adapters = _read("application", "single_app", "functions_orchestration_adapters.py")
    executor = _read("application", "single_app", "functions_orchestration_executor.py")
    rendering = _read("application", "single_app", "functions_orchestration_rendering.py")
    assert "result['failure_cause'] = {" in adapters and "'reason': str(summary or '')[:200]" in adapters
    logged = executor.index("A step returned failed.")
    assert executor.index("cause = result.pop('failure_cause', None)") < logged
    assert "result.pop('failure_cause', None)" in executor[logged:logged + 900]
    assert "A file attempt ended without its file." in rendering
    assert '"retry_delay_seconds": delay' in rendering


def test_the_log_keeps_the_answer_checks_codes(monkeypatch, caplog):
    telemetry = importlib.import_module("functions_appinsights")
    logger = logging.getLogger("test.run10.codes")
    monkeypatch.setattr(telemetry, "get_appinsights_logger", lambda: logger)
    monkeypatch.setattr(telemetry, "_load_logging_settings", lambda: {})
    with caplog.at_level(logging.INFO, logger=logger.name):
        telemetry.log_event("[ORCHESTRATION_EXECUTOR] Answer check did not pass.", level=logging.WARNING, extra={
            "stage": "task_completeness", "check_status": "incomplete", "reason_code": "requirements_unmet",
            "check_kind": "semantic", "deterministic_status": "failed",
            "candidate_validation_code": "result_layout_invalid", "native_schema_path": "steps_0_on",
        })
    (record,) = [item for item in caplog.records if getattr(item, "sc_message", "").endswith("did not pass.")]
    assert (record.sc_check_status, record.sc_reason_code) == ("incomplete", "requirements_unmet")
    assert (record.sc_check_kind, record.sc_deterministic_status) == ("semantic", "failed")
    assert record.sc_candidate_validation_code == "result_layout_invalid"
    assert record.sc_native_schema_path == "steps_0_on"


def test_an_over_long_citation_list_is_filled_one_source_at_a_time():
    runtime = _read("application", "single_app", "functions_orchestration_result_runtime.py")
    start = runtime.index("More citations than one answer's list holds.")
    block = runtime[start:start + 1800]
    assert "for queue in queues:" in block and "used + size <= MAX_DESCRIPTOR_BYTES" in block
    assert "if len(projected) < len(queues):" in block and "'citations_not_listed_count'" in block


def test_every_deployer_turns_on_http2():
    for path, text in (
        (("deployers", "bicep", "modules", "appService.bicep"), "http20Enabled: true"),
        (("deployers", "bicep", "modules", "appServiceNativePython.bicep"), "http20Enabled: true"),
        (("deployers", "terraform", "main.tf"), "http2_enabled"),
        (("deployers", "azurecli", "deploy-simplechat.ps1"), "--http20-enabled true"),
    ):
        assert text in _read(*path), path
    assert _read("deployers", "bicep", "main.json").count('"http20Enabled": true') == 3


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
