#!/usr/bin/env python3
# test_orchestration_earlier_result_sources.py
"""
Functional test for earlier kept results counted as sources in every plan rule.
Version: 1.0.177
Implemented in: 1.0.177

This test ensures that a compose step's tabular requirement is judged by one reading of where
its inputs come from: this plan's steps and the results earlier turns kept (run 22, FAA-02 t3,
"Export the summary and the underlying exceptions", refused three times with
``tabular_requirement_sources_invalid``). An earlier calculation's records, lineage and
coverage, an earlier preparation and an earlier complete records result satisfy the rules the
run time already applies to them; a composed earlier answer is still not the tables behind it;
corrections list the earlier results that hold each named document; the server derivation no
longer cuts such a document from the requirement; source coverage reads the same records; and
an edited plan is checked with the same earlier-result facts as a planned one.
"""

import importlib
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "application", "single_app"))

TABLE = "doc-flights"
DICTIONARY = "doc-dictionary"
KINDS = {TABLE: "tabular", DICTIONARY: "document"}


def _schema():
    return importlib.import_module("functions_orchestration_schema")


def _earlier(capability, output, *, operation=None, run="run-2", step="calculate", complete=True):
    return {
        "capability_id": capability, "native_section": None, "native_operation": operation,
        "output_name": output, "complete": complete,
        "producer_key": f"earlier_result:{run}:{step}:1",
    }


# What a third turn holds after FAA-02's first two: the calculations of the table, the
# preparation, the read of the dictionary, and the composed answer made from both.
PRODUCERS = {
    "saved_records": _earlier("tabular_analyze", "records", operation="relate"),
    "saved_lineage": _earlier("tabular_analyze", "lineage", operation="relate"),
    "saved_coverage": _earlier("tabular_analyze", "coverage", operation="relate"),
    "saved_context": _earlier("tabular_analyze", "context", operation="prepare", step="prepare"),
    "saved_definitions": _earlier("document_search", "prepared", run="run-1", step="read"),
    "saved_answer": _earlier("compose", "answer", step="compose"),
}
DOCUMENTS = {
    "saved_records": [TABLE], "saved_lineage": [TABLE], "saved_coverage": [TABLE],
    "saved_context": [TABLE], "saved_definitions": [DICTIONARY], "saved_answer": [TABLE, DICTIONARY],
}


def _bound(alias=None, step_id=None, output=None, *, allow_partial=False, optional=None):
    value = {
        "binding": {"step_id": step_id, "output_name": output, "existing_result": alias},
        "allow_partial": allow_partial,
    }
    if optional is not None:
        value["optional"] = optional
    return value


def _dictionary_search():
    return {
        "step_id": "read_definitions", "capability_id": "document_search", "enabled": True,
        "arguments": {"document_ids": [DICTIONARY]}, "outputs": [{"name": "prepared", "kind": "text-v1"}],
    }


def _export_plan(inputs, requirement, *, search=True):
    steps = [_dictionary_search()] if search else []
    if search:
        inputs = {**inputs, "definitions": _bound(step_id="read_definitions", output="prepared")}
    steps.append({
        "step_id": "export", "capability_id": "compose", "enabled": True, "inputs": inputs,
        "arguments": {"tabular_requirement": requirement} if requirement is not None else {},
    })
    return {"steps": steps}


CALCULATION = {
    "records": _bound("saved_records"), "lineage": _bound("saved_lineage"),
    "coverage": _bound("saved_coverage"),
}


def _check(plan, *, producers=PRODUCERS, documents=DOCUMENTS):
    schema = _schema()
    schema.validate_plan_document_source_kinds(
        plan, KINDS, selected_document_ids=[TABLE, DICTIONARY],
        result_producers=producers, result_documents=documents,
    )
    schema.validate_plan_requirements(
        plan, {"document_ids": [TABLE, DICTIONARY]},
        result_producers=producers, result_documents=documents,
    )


def _refused(plan, *, producers=PRODUCERS, documents=DOCUMENTS):
    schema = _schema()
    with pytest.raises(schema.PlanValidationError) as caught:
        schema.validate_plan_document_source_kinds(
            plan, KINDS, selected_document_ids=[TABLE, DICTIONARY],
            result_producers=producers, result_documents=documents,
        )
    return caught.value


def test_an_export_of_an_earlier_calculation_is_accepted_in_both_modes():
    print("Testing FAA-02's export of what an earlier turn calculated...")
    for mode in ("complete_records", "calculation"):
        plan = _export_plan(dict(CALCULATION), {"mode": mode, "document_ids": [TABLE]})
        _check(plan)
        assert plan["steps"][1]["arguments"]["tabular_requirement"]["document_ids"] == [TABLE]
    # Without the server's facts about the earlier results the same plan is the one run 22
    # refused, with the counts its log recorded.
    error = _refused(
        _export_plan(dict(CALCULATION), {"mode": "complete_records", "document_ids": [TABLE]}),
        producers={}, documents={},
    )
    assert error.rule == "tabular_requirement_sources_invalid"
    assert (
        error.diagnostics["named_document_count"], error.diagnostics["upstream_document_count"],
        error.diagnostics["named_and_read_count"], error.diagnostics["upstream_producer_count"],
    ) == (1, 1, 0, 1)
    assert error.diagnostics["upstream_earlier_result_count"] == 3
    print("Test passed!")


def test_a_composed_answer_is_not_the_tables_behind_it_and_the_correction_names_holders():
    print("Testing a requirement fed only by an earlier composed answer...")
    error = _refused(_export_plan(
        {"summary": _bound("saved_answer")}, {"mode": "complete_records", "document_ids": [TABLE]},
    ))
    assert error.rule == "tabular_requirement_sources_invalid"
    assert error.feedback["tabular_requirement_document_ids_not_read_upstream"] == [TABLE]
    assert error.feedback["document_ids_read_upstream_of_this_step"] == [DICTIONARY]
    assert error.feedback["earlier_results_holding_named_documents"] == {
        TABLE: ["saved_context", "saved_coverage", "saved_lineage", "saved_records"],
    }
    assert "earlier results listed" in error.feedback["correction"]
    # A document no plan step reads and no earlier result holds is still refused, with no holder.
    error = _refused(_export_plan(
        {"summary": _bound("saved_answer")}, {"mode": "overview", "document_ids": ["doc-missing"]},
    ))
    assert error.feedback["earlier_results_holding_named_documents"] == {"doc-missing": []}
    print("Test passed!")


def test_complete_records_need_a_complete_earlier_records_input():
    print("Testing complete records from an earlier turn...")
    inputs = {**CALCULATION, "records": _bound("saved_records", allow_partial=True)}
    error = _refused(_export_plan(inputs, {"mode": "complete_records", "document_ids": [TABLE]}))
    assert error.rule == "tabular_complete_records_required"
    assert error.feedback["tabular_requirement_document_ids_without_complete_records"] == [TABLE]
    assert error.feedback["earlier_results_holding_named_documents"] == {TABLE: ["saved_records"]}
    # An earlier records result that was not complete holds nothing a complete mode can read.
    producers = {**PRODUCERS, "saved_records": {**PRODUCERS["saved_records"], "complete": False}}
    error = _refused(
        _export_plan(dict(CALCULATION), {"mode": "complete_records", "document_ids": [TABLE]}),
        producers=producers,
    )
    assert error.rule == "tabular_complete_records_required"
    assert error.feedback["earlier_results_holding_named_documents"] == {TABLE: []}
    print("Test passed!")


def test_an_earlier_calculation_answers_alone_only_as_one_calculation():
    print("Testing an earlier calculation in calculation mode...")
    split = {**PRODUCERS, "saved_lineage": _earlier("tabular_analyze", "lineage", operation="relate", run="run-1")}
    error = _refused(
        _export_plan(dict(CALCULATION), {"mode": "calculation", "document_ids": [TABLE]}), producers=split,
    )
    assert error.rule == "tabular_calculation_required"
    without_coverage = {key: value for key, value in CALCULATION.items() if key != "coverage"}
    error = _refused(_export_plan(without_coverage, {"mode": "calculation", "document_ids": [TABLE]}))
    assert error.rule == "tabular_calculation_required"
    print("Test passed!")


def test_a_calculation_answer_reads_an_earlier_preparation_and_calculation():
    print("Testing a calculation answer from earlier results...")
    inputs = {
        "preparation": _bound("saved_context"),
        "records": _bound("saved_records", optional=True), "lineage": _bound("saved_lineage", optional=True),
        "coverage": _bound("saved_coverage", optional=True),
    }
    requirement = {"mode": "calculation_answer", "version": "tabular-calculation-answer-v1", "document_ids": [TABLE]}
    _check(_export_plan(inputs, requirement))
    error = _refused(_export_plan({**inputs, "preparation": _bound("saved_context", allow_partial=True)}, requirement))
    assert error.rule == "tabular_preparation_required"
    print("Test passed!")


def test_an_earlier_result_adds_no_obligation_to_declare_a_requirement():
    print("Testing a plan that reads earlier records without a requirement...")
    _check(_export_plan(dict(CALCULATION), None))
    print("Test passed!")


def test_the_derivation_keeps_documents_an_earlier_result_holds():
    print("Testing the server's requirement narrowing...")
    schema = _schema()
    named = {"mode": "complete_records", "document_ids": [TABLE, DICTIONARY]}

    def derive(plan, **facts):
        derived_plan, derived = schema.derive_plan_defaults(plan, **facts)
        return derived_plan["steps"][-1]["arguments"].get("tabular_requirement"), derived

    # The table only an earlier calculation holds stays named beside the one a step reads.
    requirement, derived = derive(
        _export_plan(dict(CALCULATION), dict(named)), result_producers=PRODUCERS, result_documents=DOCUMENTS,
    )
    assert requirement["document_ids"] == [TABLE, DICTIONARY] and "tabular_requirement_sources" not in derived
    # Without the facts the earlier table was cut (the class this fix removes).
    requirement, derived = derive(_export_plan(dict(CALCULATION), dict(named)))
    assert requirement["document_ids"] == [DICTIONARY] and "tabular_requirement_sources" in derived
    # A step reading only earlier calculations keeps its requirement.
    only_earlier = _export_plan(dict(CALCULATION), {"mode": "calculation", "document_ids": [TABLE]}, search=False)
    requirement, derived = derive(only_earlier, result_producers=PRODUCERS, result_documents=DOCUMENTS)
    assert requirement == {"mode": "calculation", "document_ids": [TABLE]}
    # A step reading only an earlier composed answer reads no table: its requirement is removed.
    composed = _export_plan(
        {"summary": _bound("saved_answer")}, {"mode": "complete_records", "document_ids": [TABLE]}, search=False,
    )
    requirement, derived = derive(composed, result_producers=PRODUCERS, result_documents=DOCUMENTS)
    assert requirement is None and "tabular_requirement_sources" in derived
    print("Test passed!")


def test_source_coverage_and_the_reading_agree():
    print("Testing source coverage through the shared reading...")
    schema = _schema()
    plan = _export_plan({"summary": _bound("saved_answer")}, None, search=False)
    assert schema.effective_plan_document_ids(plan, {}, DOCUMENTS) == [TABLE, DICTIONARY]
    steps_by_id = {step["step_id"]: step for step in _export_plan(dict(CALCULATION), None)["steps"]}
    sources = schema.step_input_sources(
        steps_by_id["export"], steps_by_id, result_producers=PRODUCERS, result_documents=DOCUMENTS,
    )
    assert [(source["origin"], source["direct"], source["document_ids"]) for source in sources] == [
        ("earlier_result", True, [TABLE]), ("earlier_result", True, [TABLE]),
        ("earlier_result", True, [TABLE]), ("plan_step", True, [DICTIONARY]),
    ]
    assert {source["producer_key"] for source in sources[:3]} == {"earlier_result:run-2:calculate:1"}
    print("Test passed!")


def test_retained_result_producers_name_the_step_attempt_that_made_each_result():
    print("Testing the server's facts about earlier results...")
    schema = _schema()

    def reference(run, step, status="complete"):
        return SimpleNamespace(
            producer=SimpleNamespace(run_id=run, step_id=step, attempt_index=2),
            completeness=SimpleNamespace(status=status),
        )

    details = {
        "saved_records": {"produced_by": "tabular_analyze", "output_name": "records", "native_operation": "relate"},
        "saved_lineage": {"produced_by": "tabular_analyze", "output_name": "lineage", "native_operation": "relate"},
    }
    producers = schema.retained_result_producers(
        {"saved_records": reference("run-9", "calc"), "saved_lineage": reference("run-9", "calc", "partial"),
         "saved_unknown": reference("run-9", "other")},
        details,
    )
    assert set(producers) == {"saved_records", "saved_lineage"}
    assert producers["saved_records"]["producer_key"] == producers["saved_lineage"]["producer_key"]
    assert producers["saved_records"]["native_operation"] == "relate"
    assert producers["saved_records"]["complete"] is True and producers["saved_lineage"]["complete"] is False

    services = importlib.import_module("functions_orchestration_services")
    bounded = services._bounded_result_details({
        "saved_records": {
            "produced_by": "tabular_analyze", "output_name": "records", "item_count": 1,
            "native_operation": "relate", "question": "x" * (services.RESULT_DETAILS_MAX_BYTES + 1),
        },
    })
    assert bounded["saved_records"]["details_not_listed"] is True
    assert bounded["saved_records"]["native_operation"] == "relate"
    print("Test passed!")


def test_an_edited_plan_is_checked_with_the_earlier_result_facts(monkeypatch):
    print("Testing plan editing with earlier results...")
    editing = importlib.import_module("functions_orchestration_plan_editing")
    ref = SimpleNamespace(
        producer=SimpleNamespace(run_id="run-2", step_id="calculate", attempt_index=1),
        completeness=SimpleNamespace(status="complete"),
    )
    checks = {}

    def record(name, stop=False):
        def check(plan, *args, **kwargs):
            checks[name] = kwargs
            if stop:
                raise RuntimeError("checked")
        return check

    monkeypatch.setattr(editing, "plan_revision_contract_version", lambda plan, context: 2)
    monkeypatch.setattr(editing, "resolve_revision_result_aliases", lambda *a, **k: {"saved_records": ref})
    monkeypatch.setattr(editing, "resolve_revision_export_catalog", lambda catalog: None)
    monkeypatch.setattr(editing, "resolve_elicitation_references", lambda *a, **k: None)
    monkeypatch.setattr(editing, "_available_sources", lambda *a, **k: [])
    monkeypatch.setattr(editing, "_revision_catalogs", lambda *a, **k: ([], [], {}))
    monkeypatch.setattr(editing, "resolve_available_capabilities", lambda *a, **k: [])
    monkeypatch.setattr(editing, "with_headless_capability_ids", lambda *a, **k: None)
    monkeypatch.setattr(editing, "workflow_planning_option", lambda *a, **k: {})
    monkeypatch.setattr(
        editing, "normalize_plan", lambda plan, *a, **k: {**plan, "validation": {"errors": [], "repairs": []}},
    )
    monkeypatch.setattr(editing, "validate_plan_document_source_kinds", record("source_kinds"))
    monkeypatch.setattr(editing, "validate_plan_requirements", record("requirements", stop=True))

    def facts(aliases):
        assert set(aliases) == {"saved_records"}
        return {
            "details": {"saved_records": {
                "produced_by": "tabular_analyze", "output_name": "records", "native_operation": "relate",
            }},
            "documents": {"saved_records": [TABLE]},
        }

    with pytest.raises(RuntimeError):
        editing.validate_edited_plan(
            {"steps": []}, {"conversation_id": "conversation-1", "turn_id": "turn-1", "seeds": {}},
            "owner", {}, {}, result_alias_facts=facts,
        )
    for name in ("source_kinds", "requirements"):
        assert checks[name]["result_documents"] == {"saved_records": [TABLE]}
        assert checks[name]["result_producers"]["saved_records"]["producer_key"] == "earlier_result:run-2:calculate:1"
    print("Test passed!")


if __name__ == "__main__":
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_")]
    failed = 0
    for test in tests:
        try:
            if test.__code__.co_argcount:
                print(f"Skipping {test.__name__} outside pytest (needs monkeypatch).")
                continue
            test()
        except Exception as exc:
            failed += 1
            print(f"Test failed: {exc}")
            import traceback
            traceback.print_exc()
    sys.exit(1 if failed else 0)
