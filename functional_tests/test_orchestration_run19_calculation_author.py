#!/usr/bin/env python3
# test_orchestration_run19_calculation_author.py
"""
Functional test for run 19 group A: the calculation author that restated a declared rule.
Version: 1.0.95
Implemented in: 1.0.95

This test ensures that a calculation author is pointed at what blocks its program:

- A rule stated again, when the author's last program already states it fully (no
  rule_fields gap), is refused with the finding that program was returned for: its
  category, check and feedback. A rule the last program does not state, or states with a
  gap, is refused as before.
- An effective_interval_overlap finding names the colliding right rows (key values, start,
  end, row position), bounded, and says how many pairs it did not list.
- A refused statement keeps the last program's open finding, so the next refusal and the next
  attempt hold it. The whole loop (TRE-14 t1) and the next attempt are exercised in
  test_orchestration_relational_results.py (mutations rule_after_program_finding and
  prior_attempt_refused_after_program).
"""

import importlib
import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from functions_tabular_relational import TabularRelationalError  # noqa: E402
from test_orchestration_run12_findings import _effective_spec  # noqa: E402
from test_orchestration_run18_calculation_rules import (  # noqa: E402
    _declaring, _refused, _statement, _told, RULE,
)
from test_tabular_relational_calculations import run  # noqa: E402


def _native():
    return importlib.import_module("functions_orchestration_native_results")


HEADERS = {"ledger": ["program", "amount"]}
OVERLAP = {
    "category": "relational_match_ambiguous", "check": "effective_interval_overlap", "step_index": 2,
    "feedback": {"right_keys_whose_intervals_collide": 1},
}


def _told_twice():
    """What the author holds after the rule was refused once as declarable."""
    first = _refused(_statement(RULE), HEADERS)
    return [_told(first)]


def test_a_rule_stated_again_is_answered_with_the_open_finding_of_a_program_that_states_it():
    native = _native()
    program = _declaring(["invoice_value_usd"], ["invoice_value_usd"])
    again = _refused(
        _statement(RULE), HEADERS, _told_twice(), last_program=program,
        last_finding={**OVERLAP, "program": program},
    )
    feedback = again.feedback
    assert feedback["statement_made_again"] is True
    assert feedback["last_program"]["rule_fields_gap"] == []
    assert feedback["last_program_states_this_rule"] is True
    # The finding as given, without the program it is about.
    assert feedback["last_program_finding"] == {
        key: OVERLAP[key] for key in ("category", "check", "step_index", "feedback")
    }
    assert "last_program_finding" in feedback["what_blocks_the_last_program"]
    # It is a new finding to its author, so the author is asked again.
    plain = _refused(_statement(RULE), HEADERS, _told_twice(), last_program=program)
    assert "last_program_finding" not in plain.feedback
    assert native._finding_identity(native._safe_program_correction(again)) != native._finding_identity(
        native._safe_program_correction(plain)
    )


@pytest.mark.parametrize("case", ["gap", "other_rule", "first_statement"])
def test_the_open_finding_is_given_only_for_a_rule_made_again_that_the_program_states_fully(case):
    program = _declaring([], ["invoice_value_usd"]) if case == "gap" else _declaring(
        ["invoice_value_usd"], ["invoice_value_usd"],
    )
    if case == "other_rule":
        program["rules_not_defined"][0]["name"] = "another rule"
    told = [] if case == "first_statement" else _told_twice()
    error = _refused(_statement(RULE), HEADERS, told, last_program=program, last_finding=OVERLAP)
    assert "last_program_finding" not in error.feedback
    assert "last_program_states_this_rule" not in error.feedback
    if case == "gap":
        # The gap is what the author is given instead (from 1.0.88).
        assert error.feedback["last_program"]["rule_fields_gap"][0]["rule"] == RULE


def test_the_open_finding_of_the_last_program_is_read_from_what_its_author_holds():
    native = _native()
    program = {"steps": []}
    assert native._program_open_finding(None) is None
    # A finding with no program, a result under review and a cut reply have none.
    assert native._program_open_finding(dict(OVERLAP)) is None
    assert native._program_open_finding({"category": native.RESULT_REVIEW, "program": program}) is None
    assert native._program_open_finding({"category": "generation_incomplete", "program": program}) is None
    # A returned program stands on its finding, other findings of its pass included.
    also = [{"category": "relational_column_missing", "check": "column_missing", "step_index": 0}]
    assert native._program_open_finding({**OVERLAP, "also": also, "program": program}) == {**OVERLAP, "also": also}
    # A refused statement keeps the one it was made after; one made before any finding has none.
    refused = {"category": native.STATEMENT_REFUTED, "check": "statement_rule_declarable", "program": program}
    assert native._program_open_finding(refused) is None
    assert native._program_open_finding({**refused, native.PROGRAM_FINDING: dict(OVERLAP)}) == OVERLAP
    # The key is not part of what the author is told, so it changes no finding's identity.
    assert native._finding_identity({**refused, native.PROGRAM_FINDING: dict(OVERLAP)}) == native._finding_identity(
        refused,
    )


def test_colliding_right_rows_are_named_and_bounded():
    relational = importlib.import_module("functions_tabular_relational")
    bound = relational.EFFECTIVE_INTERVAL_COLLISIONS_MAX
    long_key = "X" * (relational.FEEDBACK_CELL_CHARS + 20)
    rows = [b"currency,start,end,price,id"]
    # One more colliding pair than the finding lists, each key its own currency.
    for index in range(bound + 1):
        key = long_key if index == 0 else f"C{index}"
        rows.append(f"{key},2026-01-01,2026-06-30,1,a{index}".encode())
        rows.append(f"{key},2026-03-01,2026-12-31,1,b{index}".encode())
    sources = {"sales": b"currency,date,quantity\nC1,2026-03-01,1\n", "catalog": b"\n".join(rows) + b"\n"}
    with pytest.raises(TabularRelationalError) as error:
        run(_effective_spec(), sources)
    feedback = error.value.feedback
    assert error.value.detail["check"] == "effective_interval_overlap"
    assert feedback["right_keys_whose_intervals_collide"] == bound + 1
    assert len(feedback["colliding_right_rows"]) == bound
    assert feedback["colliding_pairs_not_listed"] == 1
    first = feedback["colliding_right_rows"][0]
    assert first["right_key_values"] == {"catalog.currency": long_key[:relational.FEEDBACK_CELL_CHARS]}
    assert [row["right_row_position"] for row in first["rows"]] == [0, 1]
    assert first["how"] == "one_ends_after_the_next_starts"
    # The run log keeps the closed detail only: no key value or date reaches it.
    assert "C1" not in str(error.value.detail) and "2026" not in str(error.value.detail)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
