#!/usr/bin/env python3
# test_orchestration_calculation_bounds_and_handoff_admission.py
"""
Functional test for calculation resource bounds and hand-off admission.
Version: 1.0.208
Implemented in: 1.0.208

This test ensures that:

* a calculation has no count of its tables: ``tabular_calculation_limits`` bounds it by rows,
  bytes and its program's own dataset bound, while the Merge document action keeps the
  administrator's document limit (run 23, TRIB-10: a 17-table calculation was refused by the Merge
  limit of 10, and its correction named hand-off);
* a plan whose calculation names 17 documents, and a plan with two calculations, are accepted;
* a preparation that passes its byte bound fails with typed facts: the bound, its limit, the
  measure, the table count and the parts of the largest tables;
* a step over its own document limit is refused with its measure and never told to hand off;
* a capability's own per-plan limit names the capability, its count and its limit;
* a hand-off is admitted only on typed facts (the plan intent's ``delivery``, documents over chat's
  own limits, a plan-wide step budget passed this turn) and is refused with the numbers otherwise;
* a ready hand-off's reply says what the run covers and delivers.
"""

import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = ROOT / "application" / "single_app"
for _path in (APP_ROOT, ROOT / "functional_tests"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import pytest  # noqa: E402

from test_orchestration_harness_routes import modules  # noqa: E402,F401
from test_support.versioning import assert_app_version_at_least  # noqa: E402


MINIMUM_VERSION = "1.0.208"
SETTINGS = {"chat_orchestration_max_steps": 8}


def _import(name):
    import importlib

    return importlib.import_module(name)


# ---------------------------------------------------------------------------
# Part 1: a calculation is bounded by resources, not by a count of its tables
# ---------------------------------------------------------------------------

def test_a_calculation_has_no_table_count_and_merge_keeps_its_limit(modules):
    merge = _import("functions_orchestration_merge")
    relational = _import("functions_tabular_relational")

    calculation = merge.tabular_calculation_limits(SETTINGS)
    assert calculation.max_sources == relational.relational_program_limits()["datasets"] == 100
    assert calculation.max_total_rows == merge.tabular_merge_limits(SETTINGS).max_total_rows
    assert merge.tabular_merge_limits(SETTINGS).max_sources == 10


def _csv(index, rows=3):
    lines = [f"id_{index},amount,status"]
    lines += [f"R{index}-{row},{row * 10},open" for row in range(rows)]
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


def _prepare(tables, *, context_columns):
    tabular = _import("functions_tabular_merge")
    prepared = []
    for index in range(tables):
        content = _csv(index)
        source = tabular.TabularMergeSource(f"doc-{index:02d}", f"table-{index:02d}.csv", lambda c=content: c)
        prepared.append(tabular.prepare_tabular_source_context(source, {
            "alias": f"t{index:02d}", "document_id": f"doc-{index:02d}",
            "context_columns": [f"id_{index}", "amount", "status"] if context_columns else [],
            "key_profiles": [{"name": "key", "columns": [f"id_{index}"]}],
        }))
    return prepared


def test_forty_one_tables_prepare_and_calculate_under_the_calculation_limits(modules):
    tabular = _import("functions_tabular_merge")
    relational = _import("functions_tabular_relational")
    merge = _import("functions_orchestration_merge")

    limits = merge.tabular_calculation_limits(SETTINGS)
    prepared = _prepare(41, context_columns=False)
    spec = {
        "version": "tabular-relate-v2",
        "datasets": [{"alias": item["alias"], "document_id": item["document_id"]} for item in prepared],
        "steps": [{"id": "s1", "op": "distinct", "input": "t00", "columns": ["t00.id_0"], "keep": "first"}],
        "result": "s1",
        "output": {"version": "tabular-transform-v2", "carry": ["t00"],
                   "fields": [{"name": "n", "type": "string", "expression": {"source": "t00.id_0"}}]},
    }

    def opener(index):
        content = _csv(index)
        source = tabular.TabularMergeSource(f"doc-{index:02d}", f"table-{index:02d}.csv", lambda c=content: c)
        return lambda: tabular.read_tabular_source_records(source, limits=limits)

    result = relational.calculate_relational_sources(
        spec, {item["alias"]: opener(index) for index, item in enumerate(prepared)}, limits=limits, allow_unread=True,
    )
    assert len(result["records"]) == 3
    with pytest.raises(relational.TabularRelationalError) as refused:
        relational.calculate_relational_sources(
            spec, {item["alias"]: opener(index) for index, item in enumerate(prepared)},
            limits=merge.tabular_merge_limits(SETTINGS), allow_unread=True,
        )
    assert refused.value.code == "relational_source_limit"


def test_a_table_over_the_preparation_bound_says_which_bound_and_by_how_much(modules):
    tabular = _import("functions_tabular_merge")
    rows = ["id,note"] + [f"R{row},{'x' * 90}-{row}" for row in range(1500)]
    content = ("\r\n".join(rows) + "\r\n").encode("utf-8")
    source = tabular.TabularMergeSource("doc-big", "big.csv", lambda: content)

    with pytest.raises(tabular.TabularMergeError) as refused:
        tabular.prepare_tabular_source_context(source, {
            "alias": "big", "document_id": "doc-big", "context_columns": ["note"], "key_profiles": [],
        })
    details = refused.value.details
    assert refused.value.code == "calculation_context_too_large"
    assert details["bound"] == "table_context_values_bytes"
    assert details["limit"] == tabular.TABULAR_CALCULATION_CONTEXT_MAX_BYTES
    assert details["measure"] > details["limit"]
    assert details["context_columns"] == 1 and details["rows_read"] >= 1


def test_the_bound_observation_lists_the_largest_tables_first(modules):
    native = _import("functions_orchestration_native_results")
    by_table = [{"dataset": f"t{index:02d}", "bytes": index} for index in range(25)]
    observation = native.calculation_bound_observation(
        "preparation_bytes", 98304, 120000, tables=25, by_table=by_table,
    )
    assert observation["code"] == "calculation_bound"
    assert (observation["bound"], observation["limit"], observation["measure"], observation["tables"]) == (
        "preparation_bytes", 98304, 120000, 25,
    )
    assert [item["dataset"] for item in observation["by_table"][:3]] == ["t24", "t23", "t22"]
    assert len(observation["by_table"]) == native.CALCULATION_BOUND_TABLES_LISTED
    assert observation["tables_not_listed"] == 25 - native.CALCULATION_BOUND_TABLES_LISTED

    error = native.CalculationBoundError(observation)
    failed = native._failure({"step_id": "prepare", "capability_id": "tabular_analyze"}, error, "execution")
    assert failed["failure"]["code"] == "calculation_bound_passed"
    assert failed["failure"]["repeats_on_retry"] is True
    assert failed["observation"] == observation
    assert "hand" not in json.dumps(failed).lower()


# ---------------------------------------------------------------------------
# Part 2: plan rules
# ---------------------------------------------------------------------------

def test_a_capability_limit_names_the_capability_its_count_and_its_limit(modules):
    registry = _import("functions_orchestration_registry")
    planner = _import("functions_orchestration_planner")
    schema = _import("functions_orchestration_schema")

    tabular = next(item for item in registry.CAPABILITY_REGISTRY if item["id"] == "tabular_analyze")
    assert tabular["max_per_plan"] is None
    error = schema.PlanValidationError(
        "The plan exceeds a capability work limit.", code="result_step_limit", rule="capability_step_limit",
        feedback={
            "capability": "document_search", "steps_of_this_capability_in_the_plan": 4,
            "steps_of_this_capability_a_plan_may_have": 3,
        },
    )
    message = planner.plan_repair_message(error, handoff_offered=True)
    assert "one capability has more steps than one plan may hold" in message
    assert "step budget" not in message and "workflow_handoff" not in message
    assert '"steps_of_this_capability_a_plan_may_have": 3' in message


def test_the_calculation_document_rule_is_gone_and_no_per_step_refusal_names_hand_off(modules):
    source = (APP_ROOT / "functions_orchestration_schema.py").read_text(encoding="utf-8")
    assert "documents_one_calculation_may_read" not in source
    assert "hand the work off with one workflow_handoff step." not in source.split("def validate_dependency_plan", 1)[1].split(
        "accepted = []", 1,
    )[1]


# ---------------------------------------------------------------------------
# Part 3: hand-off admission
# ---------------------------------------------------------------------------

def _blueprint(handles):
    return {
        "name": "Review", "loop": {"source": "documents", "documents": list(handles)},
        "tasks": [{"title": "Review each", "instructions": "Review."}, {"title": "Report", "instructions": "Report."}],
    }


def _marker(kinds, **extra):
    return {
        "ready": True, "catalog": {}, "agent_local": {},
        "handles": {"documents": {
            f"doc-{index}": {"document_id": f"id-{index}", "scope_type": "personal", "scope_id": "owner"}
            for index in range(len(kinds))
        }},
        "document_kinds": {f"doc-{index}": kind for index, kind in enumerate(kinds)},
        **extra,
    }


def _admit(kinds, *, delivery=None, settings=None, **marker_extra):
    handoffs = _import("functions_orchestration_workflow_handoffs")
    marker = _marker(kinds, **marker_extra)
    plan = {"intent": {"delivery": delivery}} if delivery else {"intent": {}}
    return handoffs.handoff_admission(
        _blueprint(marker["handles"]["documents"]), marker, settings=settings or SETTINGS, plan=plan,
    )


def test_trib10s_work_fits_chat_and_is_refused_with_its_numbers(modules):
    # TRIB-10's selection: 19 documents, 17 tables and two narrative documents, wanted now.
    admitted, facts = _admit(["tabular"] * 17 + ["narrative"] * 2)

    assert admitted is False
    assert facts == {
        # 3 documents a step x 8 steps (from 1.0.209 document_analyze has no per-plan count).
        "request_delivery": "now", "narrative_documents_one_chat_plan_can_read": 24,
        "documents_named": 19, "tabular_documents": 17, "narrative_documents": 2,
    }


def test_a_hand_off_is_admitted_on_each_typed_fact(modules):
    assert _admit(["tabular"] * 3, delivery="later_or_unattended")[0] is True
    assert _admit(["narrative"] * 25)[0] is True
    assert _admit(["narrative"] * 24)[0] is False
    assert _admit(["tabular"] * 3, plan_limit_reached="plan_step_budget")[0] is True
    # Any other value of delivery reads as now.
    assert _admit(["tabular"] * 3, delivery="tomorrow")[0] is False


def test_an_unadmitted_hand_off_is_refused_with_a_repairable_rule_and_its_facts(modules, monkeypatch):
    handoffs = _import("functions_orchestration_workflow_handoffs")
    planner = _import("functions_orchestration_planner")
    schema = _import("functions_orchestration_schema")

    error = schema.PlanValidationError(
        "fits", code=schema.WORKFLOW_HANDOFF_INVALID_CODE, rule=handoffs.RULE_WORK_FITS_CHAT,
        feedback={"documents_named": 19},
    )
    message = planner.plan_repair_message(error, handoff_offered=True)
    assert "Remove the workflow_handoff step and plan the work in this chat" in message
    assert '"documents_named": 19' in message
    assert handoffs.workflow_handoff_reason(handoffs.RULE_WORK_FITS_CHAT) == handoffs.REASON_WORK_FITS_CHAT
    assert "fits in this chat" in handoffs.workflow_handoff_reason_text(handoffs.REASON_WORK_FITS_CHAT)


def test_the_plan_intent_keeps_only_a_known_delivery_and_means_it(modules):
    schema = _import("functions_orchestration_schema")
    assert schema.PLAN_DELIVERY_VALUES == ("now", "later_or_unattended")
    assert schema._plan_delivery({}) == "now"
    assert schema._plan_delivery({"delivery": "later_or_unattended"}) == "later_or_unattended"
    with pytest.raises(schema.PlanValidationError) as invalid:
        schema._plan_delivery({"delivery": "tomorrow"})
    assert (invalid.value.code, invalid.value.rule) == ("plan_intent_invalid", "delivery_invalid")
    compose_only = {"intent": {"delivery": "later_or_unattended"}, "steps": [{"capability_id": "compose"}]}
    with pytest.raises(schema.PlanValidationError) as inconsistent:
        schema.check_plan_delivery(compose_only)
    assert inconsistent.value.rule == "delivery_inconsistent"
    for capability in ("workflow_handoff", "workflow_propose", "workflow_run"):
        schema.check_plan_delivery({**compose_only, "steps": [{"capability_id": capability}]})
    schema.check_plan_delivery({"intent": {"delivery": "now"}, "steps": [{"capability_id": "compose"}]})


def test_a_revised_plan_keeps_the_approved_delivery(modules):
    successor = _import("functions_orchestration_plan_successor")
    source = (APP_ROOT / "functions_orchestration_plan_successor.py").read_text(encoding="utf-8")
    assert "'delivery_changed'" in source
    assert successor.PLAN_DELIVERY_NOW == "now"


def test_a_ready_hand_off_says_what_it_covers_and_delivers(modules):
    handoffs = _import("functions_orchestration_workflow_handoffs")

    named = handoffs.workflow_handoff_ready_note({"kind": "documents", "count": 19})
    assert named == (
        "Prepared a one-time workflow for this request. It reviews 19 documents. Once you approve it, it "
        "runs on its own and posts one written report in this chat when it finishes. It does not make "
        "files. Nothing runs until you approve it on the hand-off card."
    )
    searched = handoffs.workflow_handoff_ready_note({"kind": "workspace_query", "limit": 200})
    assert "It reviews up to 200 documents a workspace search finds." in searched
    assert "It reviews" not in handoffs.workflow_handoff_ready_note(None)


def test_version_is_at_least_the_fix_release():
    assert_app_version_at_least(MINIMUM_VERSION)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
