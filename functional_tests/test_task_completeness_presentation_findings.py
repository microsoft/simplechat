# test_task_completeness_presentation_findings.py
"""
Functional test for answer-check findings about layout alone.
Version: 1.0.191
Implemented in: 1.0.6
Moved onto the claim check in: 1.0.191

A real Orchestrate run on Friday 4 December 2026 summarized the week's email with a colon after
each subject; the mail result's own layout used an em dash, and the user's saved memory asked
for no em dashes. The check made on the whole answer marked "requested_content" missing over the
separator alone, and the answer ended with "A final check of this answer could not confirm all
of it". 1.0.6 had that check type each judgment "content" or "presentation", and a presentation
finding never failed the check.

From 1.0.191 the claim check is the only check. It asks the evidence about the claims the answer
makes and lists the items from the person's own request, so a layout nobody asked for is never
a finding at all. This test ensures that a judgment saved by the check made on the whole answer
is still read as it was (a presentation one never fails, one saved before aspects is content),
and that a check made claim by claim over an answer laid out with colons passes with no
finding. The scenario's messages are invented.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "application" / "single_app"))

from functions_task_completeness import (  # noqa: E402
    PRESENTATION_ASPECT, UNMET_NOTE_HEADING, _digest, answer_deliverable_with_gaps, fails_content_check,
    public_completeness_report, unmet_requirements_note,
)
from test_task_completeness_engine import TEXT_CONTRACT, Model, run  # noqa: E402

DIGEST = "Budget review: approved on Monday.\n\nVendor call: moved to Thursday."
REQUEST = {"approved_request": "Summarize every message from this week."}


def test_a_saved_judgment_is_read_as_it_was_saved():
    # A deterministic finding is the code of a broken format rule and always fails.
    assert fails_content_check("schema_required_field_missing")
    # A judgment saved before aspects existed is content, as it was then.
    assert fails_content_check({"id": "r1", "status": "missing"})
    assert fails_content_check({"id": "r1", "status": "missing", "aspect": "content"})
    assert not fails_content_check({"id": "r1", "status": "missing", "aspect": PRESENTATION_ASPECT})
    # A saved check whose gaps have no aspect is delivered and named as before.
    saved = {
        "version": 2, "status": "incomplete", "deterministic_status": "passed", "candidate": DIGEST,
        "policy": {"enabled": True, "max_corrections": 0}, "corrections": 0, "checks": 1,
        "reason_code": "completeness_requirements_unmet",
        "requirements": [{"id": "requested_content", "requirement": "Summarize every message from this week.",
                          "status": "missing", "reason": "One message is not summarized."}],
        "attempts": [{"candidate_sha256": _digest(DIGEST),
                      "deficiencies": [{"id": "requested_content", "status": "missing"}]}],
    }
    assert answer_deliverable_with_gaps(saved)
    note = unmet_requirements_note([{**public_completeness_report(saved), "delivered_with_gaps": True}])
    assert note.startswith(UNMET_NOTE_HEADING + "\n- ") and note.count("\n- ") == 1


def test_a_layout_nobody_asked_for_is_never_a_finding():
    sentences = {"Budget review: approved on Monday.", "Vendor call: moved to Thursday."}
    result, state, _ = run(Model(sentences), candidate=DIGEST, instruction=REQUEST, contract=TEXT_CONTRACT)
    assert result == DIGEST and state["status"] == "complete" and state["corrections"] == 0
    assert not [item for item in state["requirements"] if item.get("aspect") == PRESENTATION_ASPECT]
    assert state.get("claim_findings") == []


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-q"]))
