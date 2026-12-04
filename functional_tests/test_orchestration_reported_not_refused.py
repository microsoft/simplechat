#!/usr/bin/env python3
# test_orchestration_reported_not_refused.py
"""
Functional test for reporting an unread table and an unmet answer requirement.
Version: 0.261.510
Implemented in: 0.261.510

This test ensures that a calculation whose result leaves a declared table unread is refused
only until its author has been told, and then runs and reports the tables it did not read;
and that an answer whose check finds something missing is delivered with that stated, while
an unsupported or contradicted claim, or a broken format, still withholds it.
"""

import importlib
import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from functions_tabular_relational import (  # noqa: E402
    TabularRelationalError, normalize_relational_spec, result_datasets,
)
from test_tabular_relational_calculations import join_spec, run  # noqa: E402

SOURCES = {
    "sales": b"code,quantity\n007,3\n", "catalog": b"sku,price\n007,0.10\n", "rates": b"code,rate\nUSD,1\n",
}


def _spec_with_unread_table():
    spec = join_spec()
    spec["datasets"].append({"alias": "rates", "document_id": "rates"})
    return spec


def test_an_unread_table_is_refused_until_told_and_then_reported():
    native = importlib.import_module("functions_orchestration_native_results")
    spec = _spec_with_unread_table()
    with pytest.raises(TabularRelationalError) as error:
        normalize_relational_spec(spec)
    assert error.value.code == "relational_source_unused"
    # Not yet told: the finding goes to the author as any finding does.
    assert native._unread_stands(error.value, []) is False
    assert native._unread_stands(error.value, [{"category": "relational_column_missing"}]) is False
    # Told once, in this step or the attempt before: the program stands.
    told = [native._told(native._safe_program_correction(error.value))]
    assert native._unread_stands(error.value, told) is True

    accepted = normalize_relational_spec(spec, allow_unread=True)
    assert result_datasets(accepted) == {"sales", "catalog"}
    with pytest.raises(TabularRelationalError):
        run(spec, SOURCES)
    from functions_tabular_merge import TabularMergeLimits, TabularMergeSource, read_tabular_source_records
    from functions_tabular_relational import calculate_relational_sources

    limits = TabularMergeLimits()
    data = {
        item["alias"]: (lambda source=TabularMergeSource(
            item["document_id"], "source.csv", lambda raw=SOURCES[item["document_id"]]: raw,
        ): read_tabular_source_records(source, limits=limits))
        for item in spec["datasets"]
    }
    result = calculate_relational_sources(spec, data, limits=limits, allow_unread=True)
    coverage = result["coverage"]
    assert coverage["sources_not_read"] == [{"dataset": "rates", "document_id": "rates"}]
    assert [(item["dataset"], item["read_by_result"]) for item in coverage["sources"]] == [
        ("sales", True), ("catalog", True), ("rates", False),
    ]
    assert len(result["records"]) == 1
    # A calculation that reads every table says so.
    assert run(join_spec(), SOURCES)["coverage"]["sources_not_read"] == []


def test_a_result_that_names_nothing_real_or_reads_nothing_never_stands():
    native = importlib.import_module("functions_orchestration_native_results")
    spec = _spec_with_unread_table()
    spec["result"] = "no_such_step"
    with pytest.raises(TabularRelationalError) as error:
        normalize_relational_spec(spec, allow_unread=True)
    assert error.value.code == "relational_source_unused"
    assert native._unread_stands(error.value, [{"category": "relational_source_unused"}]) is False


def _state(completeness, deficiencies, *, status="incomplete", deterministic="passed", candidate="answer"):
    return {
        "status": status, "deterministic_status": deterministic, "candidate": candidate,
        "attempts": [{"candidate_sha256": completeness._digest("answer"), "deficiencies": deficiencies}],
    }


def test_an_answer_with_something_missing_is_delivered_and_a_wrong_one_is_not():
    completeness = importlib.import_module("functions_task_completeness")
    deliverable = completeness.answer_deliverable_with_gaps
    missing = {"id": "citations", "status": "missing", "requirement": "Cite each row.", "reason": "Rows are not each cited."}
    assert deliverable(_state(completeness, [missing])) is True
    assert deliverable(_state(completeness, [missing], status="verification_unavailable")) is True
    assert deliverable(_state(completeness, [{**missing, "status": "uncertain"}])) is True
    for status in ("unsupported", "conflicting"):
        assert deliverable(_state(completeness, [missing, {**missing, "status": status}])) is False
    # A broken format, a check of a different answer, a check that never assessed, a passed check.
    assert deliverable(_state(completeness, ["The declared output format is invalid."])) is False
    assert deliverable(_state(completeness, [missing], deterministic="failed")) is False
    assert deliverable(_state(completeness, [missing], candidate="another answer")) is False
    assert deliverable({"status": "verification_unavailable", "deterministic_status": "passed", "attempts": []}) is False
    assert deliverable(_state(completeness, [missing], status="complete")) is False

    report = {"delivered_with_gaps": True, "requirements": [
        {"status": "satisfied", "requirement": "Summarize."},
        {"status": "missing", "requirement": "Cite each row.", "reason": "Rows are `not` each [cited]."},
    ]}
    note = completeness.unmet_requirements_note([None, report, {"requirements": [missing]}])
    # From 0.261.553 the reply states the requirement, not the check's reason for it.
    assert note == completeness.UNMET_NOTE_HEADING + "\n- Cite each row."
    assert completeness.unmet_requirements_note([{"requirements": [missing]}]) == ""


def test_the_delivery_is_wired_into_the_answer_step_and_the_reply():
    def read(name):
        with open(os.path.join(str(APP_ROOT), name), encoding="utf-8") as handle:
            return handle.read()

    composition = read("functions_orchestration_composition.py")
    assert "if completeness_state['status'] != 'complete' and not delivered_with_gaps:" in composition
    assert "limitations += (ANSWER_CHECK_LIMITATION,)" in composition
    assert "unmet_requirements_note(" in read("functions_orchestration_execution.py")
    native = read("functions_orchestration_native_results.py")
    assert "if not _unread_stands(unread, told):" in native
    assert native.count("allow_unread=True") == 3


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
