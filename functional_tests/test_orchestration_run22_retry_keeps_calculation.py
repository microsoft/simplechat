#!/usr/bin/env python3
# test_orchestration_run22_retry_keeps_calculation.py
"""
Functional test for run 22 fix G: a retry that "succeeded" without the calculation (TRE-10).
Version: 1.0.176
Implemented in: 1.0.176

This test ensures, on TRE-10's real saved plans and its ten real source files (fixture folder
orchestration_run22_tre10, IDs replaced), that:

- G1 (turn 1): a plan that follows a failed attempt keeps every document the approved plan
  required a calculation for in a calculation requirement. The planner's revision that dropped
  the calculation step and lowered the answer's requirement to overview is refused
  calculation_requirement_dropped, naming the ten documents; a revision that writes the
  calculation again with another question passes; the planner is told what must stay
  (calculation_required_for) before it writes. Turn 2's two attempts, which ran the same plan,
  pass unchanged.
- G2 (turn 2): the preparation lists a text value longer than the short lists take, apart,
  under long_text_values, from the table budget the short lists leave. With turn 2's real
  preparation request, which asked for the rule column of one file only, each of the other nine
  files' rule is now given whole (before: "1 value too long to list"), and the preparation stays
  inside its size limit with nothing withdrawn. Turn 1's preparation, which asked for the rule
  column everywhere, is unchanged. Long lists are cut by the existing closed reasons and are the
  first to give way to the preparation's size limit.
"""

import csv
import importlib
import io
import json
import os
import sys
from copy import deepcopy
from pathlib import Path

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from functions_orchestration_plan_successor import (  # noqa: E402
    PLAN_REVISION_CODE, PlanRevision, calculation_requirements, check_successor_plan,
)
from functions_orchestration_result_contracts import canonical_bytes  # noqa: E402
from functions_orchestration_schema import PlanValidationError  # noqa: E402
from functions_tabular_merge import (  # noqa: E402
    TABULAR_CALCULATION_CONTEXT_MAX_BYTES, TabularMergeLimits, TabularMergeSource,
    prepare_tabular_source_context, withdraw_text_column_listings,
)

# The module itself, for the limits a test reads or patches.
merge = importlib.import_module("functions_tabular_merge")

FIXTURE = Path(__file__).parent / "fixtures" / "orchestration_run22_tre10"
PLANS = json.loads((FIXTURE / "plans.json").read_text(encoding="utf-8"))
DOCUMENTS = [
    "doc-po", "doc-contract", "doc-bank", "doc-ledger", "doc-invoice",
    "doc-vendor", "doc-adjustment", "doc-fx", "doc-budget", "doc-receipt",
]


def _t1_revised():
    """Turn 1's revision as the planner wrote it: the kept preparation, then the answer alone."""
    approved = PLANS["t1"]["approved"]
    revised = deepcopy(approved)
    kept = [step for step in approved["steps"] if step["step_id"] in PLANS["t1"]["revised"]["kept"]]
    revised["steps"] = deepcopy(kept) + deepcopy(PLANS["t1"]["revised"]["new_steps"])
    revised["final_response"] = deepcopy(PLANS["t1"]["revised"]["final_response"])
    return revised


def _refused(call):
    with pytest.raises(PlanValidationError) as refused:
        call()
    assert refused.value.code == PLAN_REVISION_CODE
    return refused.value


# --- G1: a revised plan keeps the calculation the approved plan required ----------------------

def test_turn_1s_revision_that_dropped_the_calculation_is_refused():
    approved = PLANS["t1"]["approved"]
    assert calculation_requirements(approved) == dict.fromkeys(DOCUMENTS, "calculation")
    revised = _t1_revised()
    # What the planner wrote: no calculation step, and the answer lowered to overview.
    assert not any(step["arguments"].get("native_operation") == "relate" for step in revised["steps"])
    assert revised["steps"][-1]["arguments"]["tabular_requirement"]["mode"] == "overview"
    refused = _refused(lambda: check_successor_plan(
        approved, revised, {"prepare_september_context"}, selected_document_ids=DOCUMENTS,
    ))
    assert refused.rule == "calculation_requirement_dropped"
    assert refused.feedback["documents_no_longer_calculated"] == [
        {"mode": "calculation", "document_ids": sorted(DOCUMENTS)},
    ]
    assert refused.feedback["calculation_required_for"] == [
        {"mode": "calculation", "document_ids": sorted(DOCUMENTS)},
    ]


def test_a_revision_that_writes_the_calculation_again_passes():
    approved = PLANS["t1"]["approved"]
    revised = deepcopy(approved)
    calculation, answer = deepcopy(revised["steps"][1]), deepcopy(revised["steps"][2])
    # Another question for the step that failed, under a step ID of its own.
    calculation["step_id"] = "reconcile_september_spending_v2"
    calculation["arguments"]["question"] = (
        "Calculate the record-level reconciliation the sources' file rules define, and state any "
        "rule they do not define in rules_not_defined."
    )
    for value in answer["inputs"].values():
        value["binding"]["step_id"] = calculation["step_id"]
    answer["depends_on"] = [calculation["step_id"]]
    answer["step_id"] = "write_reconciliation_report_v2"
    revised["steps"] = [revised["steps"][0], calculation, answer]
    revised["final_response"]["step_id"] = answer["step_id"]
    check_successor_plan(approved, revised, {"prepare_september_context"}, selected_document_ids=DOCUMENTS)


def test_lowering_the_mode_alone_or_naming_fewer_documents_is_refused():
    approved = PLANS["t1"]["approved"]
    for mode in ("overview", "complete_records"):
        lowered = deepcopy(approved)
        lowered["steps"][2]["arguments"]["tabular_requirement"]["mode"] = mode
        refused = _refused(lambda: check_successor_plan(approved, lowered, set(), selected_document_ids=DOCUMENTS))
        assert refused.rule == "calculation_requirement_dropped"
    fewer = deepcopy(approved)
    fewer["steps"][2]["arguments"]["tabular_requirement"]["document_ids"] = DOCUMENTS[:9]
    refused = _refused(lambda: check_successor_plan(approved, fewer, set(), selected_document_ids=DOCUMENTS))
    assert refused.feedback["documents_no_longer_calculated"] == [
        {"mode": "calculation", "document_ids": ["doc-receipt"]},
    ]
    # A disabled step requires nothing.
    disabled = deepcopy(approved)
    disabled["steps"][2]["enabled"] = False
    assert calculation_requirements(disabled) == {}


def test_turn_2s_attempts_ran_the_same_plan_and_pass():
    plan = PLANS["t2"]["plan"]
    assert PLANS["t2"]["failure"]["calculation_revisable"] is True
    check_successor_plan(plan, deepcopy(plan), {"prepare_reconciliation_context"}, selected_document_ids=DOCUMENTS)


def test_the_planner_is_told_what_must_still_be_calculated():
    approved = PLANS["t1"]["approved"]
    record = {
        "id": "run-1", "status": "failed", "attempt_index": 1, "plan": deepcopy(approved),
        "seeds": {"document_ids": DOCUMENTS},
    }
    rows = [
        {"step_id": "prepare_september_context", "capability_id": "tabular_analyze", "status": "completed"},
        {"step_id": "reconcile_september_spending", "capability_id": "tabular_analyze", "status": "failed",
         "failure": dict(PLANS["t1"]["failure"])},
        {"step_id": "write_reconciliation_report", "capability_id": "compose", "status": "skipped",
         "failure": {"code": "dependency_unavailable"}},
    ]
    context = PlanRevision(record, rows, {"prepare_september_context"}).context()
    assert context["calculation_required_for"] == [{"mode": "calculation", "document_ids": sorted(DOCUMENTS)}]
    # A plan that required no calculation gives the planner no such entry.
    plain = deepcopy(record)
    plain["plan"]["steps"][2]["arguments"]["tabular_requirement"]["mode"] = "overview"
    assert "calculation_required_for" not in PlanRevision(plain, rows, {"prepare_september_context"}).context()
    # The revision is checked as the planner path checks it, and refused with the documents.
    revision = PlanRevision(record, rows, {"prepare_september_context"})
    refused = _refused(lambda: revision.check(_t1_revised()))
    assert refused.rule == "calculation_requirement_dropped"


def test_the_revision_instructions_describe_the_entry_and_name_no_fault():
    import functions_orchestration_planner as planner

    text = planner.PLAN_REVISION_INSTRUCTIONS
    assert "plan_revision.calculation_required_for" in text
    for name in ("allocation", "status", "join", "interval", "slide", "deck", "column", "rate limit"):
        assert name not in text.lower(), name


# --- G2: the preparation lists long text values -----------------------------------------------

def _prepare(request):
    datasets = []
    for requested in request["datasets"]:
        name = requested["document_id"].removeprefix("doc-")
        content = (FIXTURE / f"{name}.csv").read_bytes()
        source = TabularMergeSource(requested["document_id"], f"{name}.csv", lambda c=content: c)
        datasets.append(prepare_tabular_source_context(source, requested, limits=TabularMergeLimits()))
    return datasets


def _whole(datasets):
    return {
        "version": "tabular-calculation-context-v1", "analytical_request_sha256": "0" * 64,
        "source_snapshots": [{"document_id": d["document_id"], "content_sha256": d["content_sha256"]} for d in datasets],
        "datasets": datasets, "complete": True, "limitations": [], "profile_sha256": "0" * 64,
    }


def _rule_cells(name):
    rows = csv.DictReader(io.StringIO((FIXTURE / f"{name}.csv").read_text(encoding="utf-8")))
    return sorted({row["source_rule"].strip() for row in rows if row["source_rule"].strip()})


def _rule_entry(dataset):
    return next(entry for entry in dataset["column_values"] if entry["column"] == "source_rule")


def test_turn_2s_preparation_gives_every_files_rule_whole():
    request = PLANS["t2"]["plan"]["steps"][0]["arguments"]["preparation_request"]
    datasets = _prepare(request)
    size = len(canonical_bytes(_whole(datasets)))
    # Measured on the real files: 86,126 bytes before 1.0.176, 92,365 now, of 98,304.
    assert size <= TABULAR_CALCULATION_CONTEXT_MAX_BYTES
    assert withdraw_text_column_listings(
        datasets, size, TABULAR_CALCULATION_CONTEXT_MAX_BYTES, lambda value: len(canonical_bytes(value)),
    ) == size
    for dataset in datasets:
        name = dataset["document_id"].removeprefix("doc-")
        entry = _rule_entry(dataset)
        asked = any(item["column"] == "source_rule" for item in dataset["context_columns"])
        if asked:
            # The receipts file: its rule column was asked for, so its cells are given whole
            # there, and nothing is listed twice.
            assert name == "receipt" and "long_text_values" not in entry
            assert entry["text_longer_than_listed"] == 17
            continue
        # The nine others: one rule cell of 535 to 814 characters, now listed whole.
        rules = _rule_cells(name)
        assert len(rules) == 1 and len(rules[0]) > merge.TABULAR_COLUMN_TEXT_VALUE_MAX_LENGTH
        assert entry["long_text_values"] == [{"value": rules[0], "count": 1}]
        assert "text_longer_than_listed" not in entry and "long_text_values_not_listed" not in entry
        assert rules[0].startswith("FILE RULE FOR ALL ROWS:")


def test_turn_1s_preparation_which_asked_for_the_rules_is_unchanged():
    request = PLANS["t1"]["approved"]["steps"][0]["arguments"]["preparation_request"]
    datasets = _prepare(request)
    assert len(canonical_bytes(_whole(datasets))) == 94172
    assert not any("long_text_values" in entry for dataset in datasets for entry in dataset["column_values"])
    for dataset in datasets:
        context = next(item for item in dataset["context_columns"] if item["column"] == "source_rule")
        assert any(
            isinstance(value["value"], str) and value["value"].startswith(("FILE RULE", "NEW FC1"))
            for value in context["distinct_values"]
        )


def _profile(content, alias="rules", context_columns=()):
    source = TabularMergeSource(alias, f"{alias}.csv", lambda: content)
    return prepare_tabular_source_context(source, {
        "alias": alias, "document_id": alias, "context_columns": list(context_columns), "key_profiles": [],
    }, limits=TabularMergeLimits())


def test_long_lists_are_cut_by_the_closed_reasons(monkeypatch):
    long = "x" * (merge.TABULAR_COLUMN_TEXT_VALUE_MAX_LENGTH + 1)
    # More distinct long values than are listed.
    many = "note\n" + "".join(f"{long}{index}\n" for index in range(merge.TABULAR_COLUMN_TEXT_VALUES_MAX + 1))
    (entry,) = _profile(many.encode())["column_values"]
    assert entry["long_text_values_not_listed"] == "more_distinct_values_than_listed"
    assert entry["text_longer_than_listed"] == merge.TABULAR_COLUMN_TEXT_VALUES_MAX + 1
    assert "long_text_values" not in entry
    # The short lists take the table budget first; a long list takes what they leave.
    table = f"label,note\nshort,{long}\n".encode()
    budget = len(json.dumps([{"value": "short", "count": 1}]).encode()) + 10
    monkeypatch.setattr(merge, "TABULAR_COLUMN_TEXT_VALUES_MAX_BYTES", budget)
    label, note = _profile(table)["column_values"]
    assert label["text_values"] == [{"value": "short", "count": 1}]
    assert note["long_text_values_not_listed"] == "table_limit" and note["text_longer_than_listed"] == 1
    # A context column lists no long values: its cells are given whole in context_columns.
    monkeypatch.undo()
    (entry,) = _profile(f"note\n{long}\n".encode(), context_columns=["note"])["column_values"]
    assert "long_text_values" not in entry and entry["text_longer_than_listed"] == 1


def test_long_lists_give_way_first_to_the_preparations_size_limit():
    long = "y" * 200
    short_rows = "".join(f"s{index:02d}{'é' * 100}\n" for index in range(50))
    datasets = [
        _profile(("code\n" + short_rows).encode(), "short_first"),
        _profile(f"rule\n{long}\n".encode(), "long_first"),
        _profile(("code\n" + short_rows).encode(), "short_last"),
    ]

    def measure(value):
        return len(canonical_bytes(value))

    size = measure(_whole(datasets))
    # A limit that the long list alone can make up for.
    limit = size - 10
    remaining = withdraw_text_column_listings(datasets, size, limit, measure)
    assert remaining == measure(_whole(datasets)) <= limit
    (rule,) = datasets[1]["column_values"]
    assert rule["long_text_values_not_listed"] == "preparation_limit" and rule["text_longer_than_listed"] == 1
    # The short lists, even the last one, keep everything they had.
    assert all("text_values" in dataset["column_values"][0] for dataset in (datasets[0], datasets[2]))
