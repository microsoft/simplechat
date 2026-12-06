#!/usr/bin/env python3
# test_orchestration_run11_findings.py
"""
Functional test for the findings of the seventh test run (build 0.261.540).
Version: 0.261.546
Implemented in: 0.261.546

This test ensures that a file left rendering whose inputs can no longer be authorized is
closed instead of being selected again on every scheduler tick; that a repeated delivery
states a failure once; that a file attempt which loses its claim says which claim and how;
that a slow run read logs where its time went; that a join whose matches contradict its
declared cardinality is told how many rows and the most matches; that a program which
reaches a size or time limit is told the rows each step produced; that an action is told
once which documents it may read and may ask again after a refused read request; that a
returned failure records where it was raised; that the planner is told which earlier
results were shown to the user as answers; and that a date column says its earliest and
latest date and a filter that keeps no rows says what it compared.
"""

import importlib
import io
import logging
import os
import sys
import types
from datetime import datetime, timedelta, timezone

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from functions_tabular_merge import TabularMergeLimits  # noqa: E402
from functions_tabular_relational import (  # noqa: E402
    PROGRAM_SIZE_LIMIT_CODES, RELATIONAL_EVALUATION_SECONDS, TabularRelationalError,
)
from test_tabular_relational_calculations import field, join_spec, run, transform  # noqa: E402

REPOSITORY = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*parts):
    with io.open(os.path.join(REPOSITORY, *parts), encoding="utf-8") as handle:
        return handle.read()


def test_a_rendering_file_that_cannot_be_authorized_is_closed(monkeypatch):
    rendering = importlib.import_module("functions_orchestration_rendering")
    refusal = PermissionError("sign-in")
    closed = []

    def service(state, retryable):
        monkeypatch.setattr(rendering, "output_failure", lambda exc: ("output_sign_in_required", retryable))

        def refuse(record, purpose):
            raise refusal

        return types.SimpleNamespace(
            store=types.SimpleNamespace(get=lambda output_id: {
                "state": state, "retryable": False, "cleanup_pending": False,
            }),
            _authorize=refuse,
            _record_failure=lambda output_id, exc, claim: closed.append((output_id, exc, claim)) or {"state": "failed"},
        )

    reconcile = rendering.OrchestrationRenderingService.reconcile
    # Not retryable: the file is closed with the refusal, and no claim is needed to close it.
    assert reconcile(service("rendering", False), "out-1") == {"state": "failed"}
    assert closed == [("out-1", refusal, None)]
    # A fault that may pass is still raised, and so is a refusal for a file that is not rendering.
    for state, retryable in (("rendering", True), ("completed", False)):
        with pytest.raises(PermissionError):
            reconcile(service(state, retryable), "out-1")
    assert len(closed) == 1


def test_a_repeated_delivery_states_a_failure_once():
    execution = _read("application", "single_app", "functions_orchestration_execution.py")
    assert "            if failure not in failures:\n                failures.append(failure)\n" in execution


def test_a_lost_file_claim_says_which_claim_and_how():
    store = importlib.import_module("functions_orchestration_output_store")
    now = datetime(2026, 12, 2, 19, 0, tzinfo=timezone.utc)
    owner = types.SimpleNamespace(clock=lambda: now)
    claim = store.OutputClaim("out-1", "token-1", 1, 3, "waiting")

    def record(token="token-1", expires=now + timedelta(seconds=60)):
        return {
            "id": "out-1", "state": "rendering", "attempt_count": 1,
            "lease": {"token": token, "generation": 3, "expires_at": expires.isoformat()},
        }

    store.OrchestrationOutputStore._owns(owner, record(), claim)
    with pytest.raises(store.OutputConflictError) as lost:
        store.OrchestrationOutputStore._owns(owner, record(expires=now - timedelta(seconds=1)), claim)
    assert lost.value.reason == "file_claim_expired"
    with pytest.raises(store.OutputConflictError) as lost:
        store.OrchestrationOutputStore._owns(owner, record(token="token-2"), claim)
    assert lost.value.reason == "file_claim_replaced"
    assert store.OutputConflictError().reason is None
    rendering = _read("application", "single_app", "functions_orchestration_rendering.py")
    assert '"ownership_reason": self.error_reason' in rendering


def test_a_slow_run_read_logs_where_its_time_went():
    route = _read("application", "single_app", "route_backend_orchestration.py")
    assert "RUN_READ_SLOW_MS = 2000" in route
    start = route.index("def log_slow_read(run_record):")
    block = route[start:start + 900]
    assert "A run read was slow." in block and "'total_ms': total_ms, **phases" in block
    for phase in ("read", "authorize", "reconcile", "project", "continuation"):
        assert f"timed('{phase}'" in route


def test_a_join_that_contradicts_its_cardinality_is_told_how_many_rows():
    # Two sales rows match one catalog row, and the join declares one row on each side.
    spec = join_spec()
    spec["steps"][0]["cardinality"] = "one_to_one"
    with pytest.raises(TabularRelationalError) as error:
        run(spec, {
            "sales": b"code,quantity\n007,3\n007,4\n008,1\n009,2\n009,5\n009,6\n",
            "catalog": b"sku,price\n007,0.10\n008,0.20\n009,0.30\n",
        })
    assert error.value.code == "relational_match_ambiguous"
    assert error.value.detail == {
        "check": "left_reuse", "role": "join_left_cardinality", "missing_count": 2, "value_count": 3,
        "step_op": "join", "step_index": 0,
    }
    assert error.value.feedback == {
        "join_declares": {"cardinality": "one_to_one"}, "left_rows": 6, "right_rows": 3,
        "left_key_columns": ["sales.code"], "right_key_columns": ["catalog.sku"],
        "right_rows_matched_by_more_than_one_left_row": 2, "most_matches_for_one_row": 3,
    }
    # A key held by several right rows is stated the same way.
    with pytest.raises(TabularRelationalError) as error:
        run(join_spec(), {
            "sales": b"code,quantity\n007,3\n",
            "catalog": b"sku,price\n007,0.10\n007,0.20\n007,0.30\n008,1\n",
        })
    assert error.value.detail["check"] == "right_cardinality"
    assert error.value.feedback["right_keys_held_by_more_than_one_right_row"] == 1
    assert error.value.feedback["most_matches_for_one_row"] == 3


def test_a_program_that_reaches_a_limit_is_told_the_rows_each_step_produced():
    native = importlib.import_module("functions_orchestration_native_results")
    relational = importlib.import_module("functions_tabular_relational")
    assert RELATIONAL_EVALUATION_SECONDS == 180
    assert PROGRAM_SIZE_LIMIT_CODES == {
        "relational_row_limit", "relational_memory_limit", "relational_work_limit", "relational_time_limit",
    }
    sales = b"code,quantity\n" + b"".join(b"%03d,1\n" % (index % 7) for index in range(700))
    spec = join_spec()
    spec["steps"].insert(0, {
        "id": "kept", "op": "filter", "input": "sales",
        "predicate": {"op": "gte", "left": {"source": "sales.quantity"}, "right": 0, "value_type": "number"},
    })
    spec["steps"][1]["left"] = "kept"
    datasets = {}

    def loader(raw):
        from functions_tabular_merge import TabularMergeSource, read_tabular_source_records

        return lambda: read_tabular_source_records(
            TabularMergeSource("source", "source.csv", lambda: raw), limits=TabularMergeLimits(),
        )

    datasets["sales"] = loader(sales)
    datasets["catalog"] = loader(b"sku,price\n" + b"".join(b"%03d,0.10\n" % index for index in range(7)))
    with pytest.raises(TabularRelationalError) as error:
        relational.calculate_relational_sources(spec, datasets, limits=TabularMergeLimits(), max_seconds=-1)
    assert error.value.code == "relational_time_limit"
    feedback = error.value.feedback
    assert feedback["limit_reached"] == "relational_time_limit" and feedback["limits"]["seconds"] == -1
    assert feedback["rows_read_from_each_dataset"] == {"sales": 700, "catalog": 7}
    assert feedback["step_running_when_reached"]["rows_in_each_input"]
    assert all(set(item) == {"step", "op", "rows"} for item in feedback["rows_after_each_finished_step"])
    # The author is given it. A limit with no rows to show (the sources' own) is still not.
    correction = native._safe_program_correction(error.value)
    assert correction["category"] == "relational_time_limit" and correction["feedback"] == feedback
    assert native._safe_program_correction(
        TabularRelationalError("relational_row_limit", detail={"check": "step_evaluation"}),
    ) is None
    source = _read("application", "single_app", "functions_orchestration_native_results.py")
    assert "max_seconds=RELATIONAL_EVALUATION_SECONDS," in source


def test_an_action_is_told_once_which_documents_it_may_read():
    actions = _read("application", "single_app", "functions_orchestration_actions.py")
    start = actions.index("unselected_rule = (")
    block = actions[start:start + 2600]
    assert block.index("if request_corrections:") < block.index("request_corrections += 1")
    assert "'selected_document_ids': list(bound_ids)," in block and "'source_read_performed': False," in block
    assert "outcome=FINDING_ASKED_AGAIN," in block and "invocation.result = FunctionResult(" in block
    # A read request the reader itself refused, having read nothing, may be asked again once.
    refused = actions.index("document_error and not request_corrections")
    block = actions[refused:refused + 1100]
    assert "invocation.result.value.get('error_code') in NATIVE_INSPECTION_ERROR_MESSAGES" in block
    assert "request_corrections += 1" in block and "return" in block
    assert actions.index("document_error and not request_corrections") < actions.index(
        "failure_code='document_action_read_failed',"
    )


def test_a_returned_failure_records_where_it_was_raised():
    adapters = importlib.import_module("functions_orchestration_adapters")
    capture = importlib.import_module("functions_orchestration_invocation_capture")
    with pytest.raises(capture.OrchestrationInvocationCaptureError) as raised:
        capture.require_invocation_capture(object())
    result = adapters._failed_result("Deep research configuration could not be attested.", raised.value)
    cause = result["failure_cause"]
    assert cause["reason"] == "Deep research configuration could not be attested."
    assert cause["error_type"] == "OrchestrationInvocationCaptureError"
    assert cause["execution_code"] == "result_external_configuration_unavailable"
    assert "functions_orchestration_invocation_capture.py:" in cause["error_site"]
    executor = _read("application", "single_app", "functions_orchestration_executor.py")
    assert "'error_site': cause.get('error_site')," in executor


def test_the_planner_is_told_which_earlier_results_were_shown_as_answers():
    services = _read("application", "single_app", "functions_orchestration_services.py")
    assert 'detail["shown_to_the_user_as_an_answer"] = True' in services
    assert 'ResultRef.from_dict(run["final_response"]) == reference' in services
    # A saved final response that cannot be read names no shown answer, and is not an error.
    assert "shown = False" in services
    composition = _read("application", "single_app", "functions_orchestration_composition.py")
    assert "A prepared answer is identical to one of its inputs." in composition


def test_a_date_columns_range_is_shown_and_a_filter_that_keeps_nothing_says_what_it_compared():
    from functions_tabular_merge import TabularMergeSource, prepare_tabular_source_context

    content = (
        b"id,day,delay,note\n"
        b"A,2026-11-10,20,2026-01-01\nB,2026-11-12T08:00:00,5,soon\nC,,30,\nD,2026-11-15,x,later\n"
    )
    context = prepare_tabular_source_context(
        TabularMergeSource("flights", "flights.csv", lambda: content),
        {"alias": "flights", "document_id": "flights", "context_columns": [], "key_profiles": []},
        limits=TabularMergeLimits(),
    )
    described = {item["column"]: item for item in context["column_values"]}
    # Every date cell counts, also one written with a time and one among text.
    assert (described["day"]["earliest_date"], described["day"]["latest_date"]) == ("2026-11-10", "2026-11-15")
    assert (described["note"]["earliest_date"], described["note"]["latest_date"]) == ("2026-01-01", "2026-01-01")
    assert "earliest_date" not in described["id"] and "earliest_date" not in described["delay"]

    spec = {
        "version": "tabular-relate-v1",
        "datasets": [{"alias": "flights", "document_id": "flights"}],
        "steps": [{"id": "yesterday", "op": "filter", "input": "flights", "predicate": {"op": "all", "values": [
            {"op": "eq", "left": {"source": "flights.day"}, "right": {"value": "2026-12-01"}, "value_type": "date"},
            {"op": "gt", "left": {"source": "flights.delay"}, "right": 15, "value_type": "number"},
            {"op": "eq", "left": {"source": "flights.id"}, "right": {"value": "A"}},
        ]}}],
        "result": "yesterday",
        "output": transform(field("id", "flights.id")),
    }
    result = run(spec, {"flights": content})
    assert result["records"] == []
    # What the filter asked of each column, and what those columns hold where they read as
    # dates or numbers (1.0.41: an observation with a closed code; text is listed without a
    # range). The day it asked for is past the days the table holds.
    assert result["coverage"]["steps"][0]["observation"] == {
        "code": "filter_outside_data_range", "step": "yesterday", "rows_given": 4, "rows_kept": 0,
        "columns_compared": [
            {"column": "flights.day", "read_as": "date", "filter_asks": [
                {"operation": "eq", "value": "2026-12-01", "value_type": "date", "outside_data_range": True},
            ], "data_range": {"earliest": "2026-11-10", "latest": "2026-11-15"},
             "cells_read": 3, "empty_cells": 1, "cells_not_read": 0},
            {"column": "flights.delay", "read_as": "number", "filter_asks": [
                {"operation": "gt", "value": 15, "value_type": "number", "outside_data_range": False},
            ], "data_range": {"lowest": "5", "highest": "30"},
             "cells_read": 3, "empty_cells": 0, "cells_not_read": 1},
            {"column": "flights.id", "read_as": "text", "filter_asks": [{"operation": "eq", "value": "A"}]},
        ],
    }
    # The author reads it in the result it reviews, and a filter that keeps a row says nothing.
    native = importlib.import_module("functions_orchestration_native_results")
    assert native._result_profile(result)["rows_after_each_step"][0]["observation"]["rows_given"] == 4
    spec["steps"][0]["predicate"]["values"][0]["right"] = {"value": "2026-11-10"}
    assert "observation" not in run(spec, {"flights": content})["coverage"]["steps"][0]


def test_the_log_keeps_the_new_codes(monkeypatch, caplog):
    telemetry = importlib.import_module("functions_appinsights")
    logger = logging.getLogger("test.run11.codes")
    monkeypatch.setattr(telemetry, "get_appinsights_logger", lambda: logger)
    monkeypatch.setattr(telemetry, "_load_logging_settings", lambda: {})
    with caplog.at_level(logging.INFO, logger=logger.name):
        telemetry.log_event("[ORCHESTRATION_RUNS] Scheduler item could not be confirmed.", level=logging.ERROR, extra={
            "stage": "scheduler_item", "scope": "output_reconcile", "ownership_reason": "file_claim_expired",
        })
    (record,) = [item for item in caplog.records if getattr(item, "sc_message", "").endswith("be confirmed.")]
    assert (record.sc_scope, record.sc_ownership_reason) == ("output_reconcile", "file_claim_expired")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
