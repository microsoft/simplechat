#!/usr/bin/env python3
# test_orchestration_run14_engine.py
"""
Functional test for the calculation engine findings of the tenth orchestration test run.
Version: 1.0.55
Implemented in: 0.261.554
A statement may name a missing rule, in: 1.0.55

This test ensures that the latest time of a group equals the cell it came from, so it can be
matched back to its row, and that a join which pairs no row at all is described to the
author who reviews the result.
"""
import os
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "application", "single_app"))

from functions_tabular_relational import RELATIONAL_COLUMN_RULES  # noqa: E402
from functions_tabular_transformations import aggregate_precise_tabular_values  # noqa: E402
from test_tabular_relational_calculations import field, run, transform  # noqa: E402

REPORTS = (
    b"report,shelter,reported_utc,occupied\n"
    b"r1,S1,2026-11-15T12:00:00Z,40\n"
    b"r2,S1,2026-11-15T16:30:00Z,35\n"
    b"r3,S2,2026-11-15T15:00:00Z,20\n"
)


def _latest_spec(right_column="latest.reported_utc"):
    return {
        "version": "tabular-relate-v1",
        "datasets": [{"alias": "occ", "document_id": "occ"}],
        "steps": [{
            "id": "latest", "op": "aggregate", "input": "occ",
            "by": [{"column": "occ.shelter", "name": "shelter"}],
            "measures": [{
                "column": "occ.reported_utc", "name": "reported_utc", "operation": "max", "value_type": "datetime",
            }],
        }, {
            "id": "current", "op": "join", "left": "occ", "right": "latest", "how": "inner",
            "cardinality": "one_to_one", "unmatched": "allow",
            "on": [
                {"left": "occ.shelter", "right": "latest.shelter"},
                {"left": "occ.reported_utc", "right": right_column},
            ],
        }],
        "result": "current",
        "output": transform(
            field("shelter", "occ.shelter"), field("report", "occ.report"),
            field("occupied", "occ.occupied", value_type="number"),
        ),
    }


def test_the_latest_time_of_a_group_equals_the_cell_it_came_from():
    print("Testing a latest time matched back to its row...")
    for cells, expected in (
        (["2026-11-15T12:00:00Z", "2026-11-15T16:30:00Z"], "2026-11-15T16:30:00Z"),
        (["2026-11-15 16:30", "2026-11-15 12:00"], "2026-11-15 16:30"),
        (["2026-11-15T16:30:00+00:00"], "2026-11-15T16:30:00+00:00"),
    ):
        assert aggregate_precise_tabular_values(iter(cells), "max", value_type="datetime") == expected
    # A day is still written one way: the time of day is left out of it.
    assert aggregate_precise_tabular_values(
        iter(["2026-11-15 16:30", "2026-11-14 12:00"]), "min", value_type="date",
    ) == "2026-11-14"
    assert "as the table writes it" in RELATIONAL_COLUMN_RULES

    calculated = run(_latest_spec(), {"occ": REPORTS})
    assert sorted((row["shelter"], row["report"]) for row in calculated["records"]) == [("S1", "r2"), ("S2", "r3")]
    print("Test passed!")


def test_a_join_that_pairs_no_row_is_described_to_the_author():
    print("Testing a join that matched nothing says so...")
    spec = _latest_spec(right_column="latest.shelter")
    calculated = run(spec, {"occ": REPORTS})
    assert calculated["records"] == []
    joined = [item for item in calculated["coverage"]["steps"] if "matched_no_rows" in item]
    assert len(joined) == 1, calculated["coverage"]["steps"]
    said = joined[0]["matched_no_rows"]
    assert said["left_rows"] == 3 and said["right_rows"] == 2 and said["normalization"] == "exact"
    assert said["left_rows_without_a_match_because"] == {"key_in_no_right_row": 3}
    assert said["length_of_the_left_key_text"]["occ.reported_utc"] == {"shortest": 20, "longest": 20}
    assert said["length_of_the_right_key_text"]["latest.shelter"] == {"shortest": 2, "longest": 2}
    # Kinds and lengths only: no cell of either table is repeated.
    assert "2026" not in str(said) and "S1" not in str(said)
    # A join that pairs rows says nothing of the kind.
    matched = run(_latest_spec(), {"occ": REPORTS})
    assert not any("matched_no_rows" in item for item in matched["coverage"]["steps"])
    print("Test passed!")


def test_an_author_that_cannot_write_the_program_says_why_and_is_not_asked_again():
    print("Testing the author's statement that no program can compute the step...")
    import functions_orchestration_native_results as native
    from functions_orchestration_schema import failure_repeats_on_retry
    from functions_tabular_relational import TabularRelationalError

    reason = "The schema has no way to split a cell that holds several values."
    assert native._author_statement({"cannot_be_written": {"reason": "  " + reason + "\n"}}) == reason
    assert native._author_statement({"cannot_be_written": reason}) == reason
    assert native._author_statement({"cannot_be_written": {"reason": "x" * 5000}}) == "x" * native.AUTHOR_REASON_CHARS
    # A program, a result review and a reply with anything else beside it are not statements.
    for reply in ({"version": "tabular-relate-v1"}, {"result_accepted": True}, [],
                  {"cannot_be_written": {"reason": reason}, "steps": []}):
        assert native._author_statement(reply) is None

    error = TabularRelationalError(
        native.PROGRAM_NOT_EXPRESSIBLE, detail={"check": "author_statement"},
        feedback={"author_reason": reason},
    )
    # It is not a fault in a program: the author is not given it back.
    assert native._safe_program_correction(error) is None
    # It is kept as the step's last finding, which the planner is given with the failed step.
    assert native._unreturned_failure(error) == {
        "category": native.PROGRAM_NOT_EXPRESSIBLE, "check": "author_statement",
        "feedback": {"author_reason": reason},
    }
    other = TabularRelationalError("relational_schema_changed")
    assert native._unreturned_failure(other) == {"category": "relational_schema_changed"}

    result = native._failure({"step_id": "calculate"}, error, "tabular_program_lowering")
    assert result["status"] == "failed"
    assert result["failure"]["calculation_cause"] == "calculation_program_invalid"
    assert result["failure"].get("calculation_revisable") is not True
    # The same plan fails the same way, so what follows is the planner's revision of it.
    assert failure_repeats_on_retry(result["failure"]) is True

    prompt = native._prepared_program_prompt("question", {}, {})
    # From 1.0.2 the statement names one thing, which the server checks; from 1.0.55 it may
    # be a business rule the sources do not define.
    assert "cannot_be_written" in prompt and "operation, column, dataset, limit or rule" in prompt
    print("Test passed!")


def test_a_text_reading_step_given_spreadsheets_says_so_and_is_not_run_again_unchanged():
    print("Testing a document analysis step that was given spreadsheets...")
    import functions_orchestration_adapters as adapters
    from functions_orchestration_result_contracts import ResultContractError
    from functions_orchestration_schema import FAILURE_MESSAGES, safe_failure

    authorized = adapters.AUTHORIZATION_STATUS_AUTHORIZED
    manifest = [
        {"document_id": "a", "authorization_status": authorized, "source_kind": "narrative"},
        {"document_id": "b", "authorization_status": authorized, "source_kind": "tabular"},
        {"document_id": "c", "authorization_status": authorized, "source_kind": "tabular"},
    ]
    try:
        adapters._require_internal_narrative_sources(manifest, ["a", "b", "c"])
        raise AssertionError("A spreadsheet was accepted by a text-reading step.")
    except ResultContractError as error:
        refused = error
    assert refused.code == "result_native_compute_required"
    assert refused.source_counts["source_count"] == 3 and refused.source_counts["tabular_source_count"] == 2
    assert refused.source_counts["narrative_source_count"] == 1

    result = adapters._narrative_sources_failure(refused)
    assert result["status"] == "failed" and result["failure"]["code"] == "narrative_sources_required"
    assert result["summary"] == FAILURE_MESSAGES["narrative_sources_required"]
    assert "spreadsheets" in result["summary"] and "could not complete" not in result["summary"]
    # The step says the same plan fails the same way: the server asks for another plan.
    assert result["failure"]["repeats_on_retry"] is True
    assert result["failure_cause"]["tabular_source_count"] == 2
    # The saved failure keeps its code and that the same plan repeats it.
    saved = safe_failure(result["failure"], step_id="analyze", capability_id="document_analyze")
    assert saved["code"] == "narrative_sources_required" and saved["repeats_on_retry"] is True
    # Any other failure of the step is reported as before.
    assert adapters._narrative_sources_failure(ResultContractError("result_runtime_unavailable")) is None
    assert adapters._narrative_sources_failure(ValueError("x")) is None
    print("Test passed!")


VENDORS = (
    b"vendor_id,name,documented_aliases\n"
    b"V1,Northwind,NW Traders | Northwind Ltd|NWT\n"
    b"V2,Contoso,Contoso Inc\n"
    b"V3,Fabrikam,\n"
)
LEDGER = b"entry,vendor_ref,amount\nL1,Northwind Ltd,100\nL2,NWT,50\nL3,Contoso Inc,25\nL4,Unknown Co,10\n"


def _alias_spec():
    return {
        "datasets": [{"alias": "vendors", "document_id": "vendors"}, {"alias": "ledger", "document_id": "ledger"}],
        "steps": [{
            "id": "alias", "op": "split", "input": "vendors",
            "column": "vendors.documented_aliases", "delimiter": "|", "name": "value",
        }, {
            "id": "named", "op": "join", "left": "ledger", "right": "alias", "how": "left",
            "cardinality": "many_to_one", "on": [{"left": "ledger.vendor_ref", "right": "alias.value"}],
        }],
        "result": "named",
        "output": transform(
            field("entry", "ledger.entry"), field("vendor", "vendors.vendor_id", nullable=True),
        ),
    }


def test_a_cell_that_lists_several_values_is_split_into_one_row_for_each():
    print("Testing the split operation...")
    from functions_tabular_relational import (
        V2_OPERATIONS, RELATIONAL_VERSION_V2, relational_spec_schema, with_operation_version,
    )

    assert "split" in V2_OPERATIONS and "A split step outputs" in RELATIONAL_COLUMN_RULES
    operations = [
        item["properties"]["op"]["const"] for item in relational_spec_schema()["properties"]["steps"]["items"]["oneOf"]
    ]
    assert "split" in operations
    spec, _ = with_operation_version(_alias_spec())
    assert spec["version"] == RELATIONAL_VERSION_V2

    # In run 14 no program could map a ledger entry to a vendor through one of its aliases.
    calculated = run(spec, {"vendors": VENDORS, "ledger": LEDGER})
    assert {row["entry"]: row["vendor"] for row in calculated["records"]} == {
        "L1": "V1", "L2": "V1", "L3": "V2", "L4": None,
    }
    said = next(item for item in calculated["coverage"]["steps"] if "rows_out" in item)
    # Three vendors become five rows: three aliases, one alias, and the vendor that has none.
    assert (said["rows_in"], said["rows_out"]) == (3, 5)
    assert said["rows_with_no_value_to_split"] == 1 and said["most_values_in_one_cell"] == 3

    # Each part is trimmed, an empty part is left out, and a row without a value is kept once.
    only = {"datasets": [_alias_spec()["datasets"][0]], "steps": [_alias_spec()["steps"][0]], "result": "alias", "output": transform(
        field("vendor", "vendors.vendor_id"), field("alias", "alias.value", nullable=True),
    )}
    only, _ = with_operation_version(only)
    rows = run(only, {"vendors": VENDORS, "ledger": LEDGER})["records"]
    assert [(row["vendor"], row["alias"]) for row in rows] == [
        ("V1", "NW Traders"), ("V1", "Northwind Ltd"), ("V1", "NWT"), ("V2", "Contoso Inc"), ("V3", None),
    ]
    print("Test passed!")


def test_a_split_of_a_column_the_table_does_not_have_is_a_finding():
    print("Testing a split of an unknown column is returned to its author...")
    import pytest
    from functions_tabular_relational import TabularRelationalError, with_operation_version

    spec = _alias_spec()
    spec["steps"][0]["column"] = "vendors.aliases"
    spec, _ = with_operation_version(spec)
    with pytest.raises(TabularRelationalError) as error:
        run(spec, {"vendors": VENDORS, "ledger": LEDGER})
    assert error.value.code == "relational_column_missing"
    print("Test passed!")


if __name__ == "__main__":
    test_the_latest_time_of_a_group_equals_the_cell_it_came_from()
    test_a_join_that_pairs_no_row_is_described_to_the_author()
    test_an_author_that_cannot_write_the_program_says_why_and_is_not_asked_again()
    test_a_text_reading_step_given_spreadsheets_says_so_and_is_not_run_again_unchanged()
    test_a_cell_that_lists_several_values_is_split_into_one_row_for_each()
    sys.exit(0)
