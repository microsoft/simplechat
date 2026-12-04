#!/usr/bin/env python3
# test_orchestration_run14_engine.py
"""
Functional test for the calculation engine findings of the tenth orchestration test run.
Version: 0.261.554
Implemented in: 0.261.554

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


if __name__ == "__main__":
    test_the_latest_time_of_a_group_equals_the_cell_it_came_from()
    test_a_join_that_pairs_no_row_is_described_to_the_author()
    sys.exit(0)
