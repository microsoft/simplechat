# test_task_completeness_presentation_findings.py
"""
Functional test for answer-check findings about layout alone.
Version: 1.0.132
Implemented in: 1.0.6

This test ensures that a finding about how an answer is laid out (a separator, punctuation,
emphasis, list or table layout) never fails the answer's check. A real Orchestrate run on
Friday 4 December 2026 summarized the week's email with a colon after each subject; the mail
result's own layout used an em dash, and the user's saved memory asked for no em dashes. The
review marked "requested_content" missing over the separator alone, two corrections could not
settle it, and the answer ended with "A final check of this answer could not confirm all of
it". A second run that day ended the same way.

The review now types each judgment with an aspect: "content" or "presentation". A
presentation finding is kept with the check, goes to the author with a correction made for
the content, and is never a reason for a correction, a failed check or a line in the reply.
A layout the user's own request or saved memory asks for is content. Also covered: a
judgment without an aspect, or with another value, is sent back once with the rule it broke,
and a judgment saved before aspects existed is read as content, as it was then. A layout
finding beside a requirement the instruction rules out still passes, and it is never a gap
the answer stated. The scenario's messages are invented.
"""

import importlib
import json
import sys
from copy import deepcopy
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "application" / "single_app"))
from functions_task_completeness import (  # noqa: E402
    CHECK_POLICY, CORRECTION_POLICY, JUDGMENT_FIELDS, NARRATIVE_OBLIGATIONS, PRESENTATION_ASPECT,
    REQUIREMENT_ASPECTS, STATED_GAPS_POLICY_KEY, UNMET_NOTE_HEADING, answer_deliverable_with_gaps,
    assessment_response_format, check_and_correct, fails_content_check, public_completeness_report,
    stated_gap_requirements, unmet_requirements_note,
)
from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401
from test_support.orchestration_harness_execution import compose_step, input_binding  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402

INSTRUCTION = {"approved_request": "Catch me up on this week's email."}
NARRATIVE = {"response_policy": "available_information", "knowledge_basis": "sources"}
DISCOVERED = {"kind": "text-v1"}
# The result lays each message out with an em dash; the saved memory asks for none. The run in
# the report had the same conflict.
EVIDENCE = {
    "mail": {
        "messages": [
            {"subject": "Quarterly plan draft", "summary": "Comments are due Wednesday."},
            {"subject": "Office move", "summary": "Desks are packed on Friday."},
        ],
        "presentation": "- {subject} — {summary}",
    },
    "saved_memory": ["Do not use em dashes."],
}
ANSWER = (
    "This week's email:\n"
    "- Quarterly plan draft: comments are due Wednesday.\n"
    "- Office move: desks are packed on Friday."
)
PASSED_WITH_LAYOUT_FINDINGS = "[ORCHESTRATION_EXECUTOR] Answer check passed with presentation findings."


def judgment(status="satisfied", *, aspect="content", reason="", candidate=ANSWER):
    return {
        "status": status, "reason": reason, "evidence_refs": [],
        "answer_quote": candidate.splitlines()[0] if status == "satisfied" else "",
        "aspect": aspect,
    }


LAYOUT = judgment(
    "missing", aspect=PRESENTATION_ASPECT,
    reason="Each subject is followed by a colon, not the dash of the result's layout.",
)


def narrative_review(candidate=ANSWER, **judgments):
    """A review of the three obligations, keyed by their IDs; each is satisfied unless given."""
    return json.dumps({"requirements": {
        identifier: judgments.get(identifier) or judgment(candidate=candidate)
        for identifier, _ in NARRATIVE_OBLIGATIONS
    }})


def discovered_review(candidate, *, messages="satisfied", separator="missing"):
    """A review that finds its own two requirements: the summaries, and their layout."""
    return json.dumps({"requirements": [
        {"id": "messages", "requirement": "Summarize every message from this week.", **judgment(
            messages, reason="" if messages == "satisfied" else "The office move is not summarized.",
            candidate=candidate,
        )},
        {"id": "separator", "requirement": "Separate each subject from its summary as the result lays it out.",
         **judgment(separator, aspect=PRESENTATION_ASPECT, reason="" if separator == "satisfied"
                    else "Each subject is followed by a colon.", candidate=candidate)},
    ]})


def check(replies, *, candidate=ANSWER, contract=NARRATIVE, max_corrections=2, diagnostics=None, policy=None):
    calls = []
    iterator = iter(replies)

    def invoke(messages, stage, *, response_format=None):
        calls.append((stage, deepcopy(messages)))
        return next(iterator)

    value, state = check_and_correct(
        candidate, instruction=INSTRUCTION, contract=contract, evidence=EVIDENCE,
        policy={"enabled": True, "max_corrections": max_corrections, **(policy or {})},
        invoke=invoke, validate=lambda text: [],
        on_diagnostic=diagnostics.append if diagnostics is not None else None,
    )
    return value, state, calls


def test_version_includes_typed_answer_check_findings():
    assert_app_version_at_least("1.0.6")


def test_an_answer_whose_only_finding_is_its_layout_passes_without_a_correction():
    value, state, calls = check([narrative_review(requested_content=LAYOUT)])
    assert value == ANSWER
    assert (state["status"], state["reason_code"], state["semantic_status"]) == ("complete", "", "completed")
    assert (state["corrections"], state["checks"]) == (0, 1)
    assert [stage for stage, _ in calls] == ["completeness_check"]
    # The finding is kept, typed, on the attempt and in the report.
    [attempt] = state["attempts"]
    assert [(item["id"], item["aspect"]) for item in attempt["deficiencies"]] == [
        ("requested_content", PRESENTATION_ASPECT),
    ]
    report = public_completeness_report(state)
    assert report["status"] == "complete"
    assert next(stage for stage in report["stages"] if stage["id"] == "semantic")["status"] == "completed"
    by_id = {item["id"]: item for item in report["requirements"]}
    assert (by_id["requested_content"]["status"], by_id["requested_content"]["aspect"]) == (
        "missing", PRESENTATION_ASPECT,
    )
    assert {by_id[name]["aspect"] for name in ("supported_claims", "information_limits")} == {"content"}
    # The reply says nothing about it, even from a report marked as delivered with gaps.
    assert not answer_deliverable_with_gaps(state)
    assert unmet_requirements_note([{**report, "delivered_with_gaps": True}]) == ""


def test_a_layout_finding_reaches_the_author_with_a_correction_made_for_the_content():
    first = "This week's email:\n- Quarterly plan draft: comments are due Wednesday."
    value, state, calls = check([
        discovered_review(first, messages="missing"),
        ANSWER,
        # The author kept the colons (the saved memory asks for no em dashes): still a pass.
        discovered_review(ANSWER),
    ], candidate=first, contract=DISCOVERED)
    assert value == ANSWER
    assert (state["status"], state["corrections"], state["checks"]) == ("complete", 1, 2)
    assert [stage for stage, _ in calls] == ["completeness_check", "completeness_correct", "completeness_check"]
    correction = json.loads(calls[1][1][-1]["content"])
    assert [(item["id"], item["status"], item["aspect"]) for item in correction["deficiencies"]] == [
        ("messages", "missing", "content"), ("separator", "missing", PRESENTATION_ASPECT),
    ]
    assert "aspect says whether it concerns the answer's content or only its presentation" in " ".join(
        calls[1][1][0]["content"].split()
    )


def test_a_content_gap_left_after_corrections_is_the_only_gap_the_reply_names():
    drafts = [
        "This week's email:\n- Quarterly plan draft: comments are due Wednesday.",
        "This week's email:\n- Quarterly plan draft: comments due Wednesday.",
        "This week's email:\n- Quarterly plan draft: comments are due on Wednesday.",
    ]
    value, state, calls = check([
        discovered_review(drafts[0], messages="missing"), drafts[1],
        discovered_review(drafts[1], messages="missing"), drafts[2],
        discovered_review(drafts[2], messages="missing"),
    ], candidate=drafts[0], contract=DISCOVERED)
    assert value == drafts[2]
    assert (state["status"], state["reason_code"]) == ("incomplete", "completeness_requirements_unmet")
    assert (state["corrections"], state["checks"]) == (2, 3)
    assert answer_deliverable_with_gaps(state)
    report = {**public_completeness_report(state), "delivered_with_gaps": True}
    assert unmet_requirements_note([report]) == UNMET_NOTE_HEADING + "\n- Summarize every message from this week."


@pytest.mark.parametrize("status", ["unsupported", "conflicting"])
def test_a_wrong_claim_beside_a_layout_finding_still_withholds_the_answer(status):
    _, state, calls = check(
        [discovered_review(ANSWER, messages=status)], contract=DISCOVERED, max_corrections=0,
    )
    assert (state["status"], state["semantic_status"]) == ("incomplete", "failed")
    assert [stage for stage, _ in calls] == ["completeness_check"]
    assert not answer_deliverable_with_gaps(state)


def test_a_layout_finding_is_neither_set_aside_nor_a_stated_gap():
    # A limits requirement the instruction rules out is set aside (0.261.554), and the layout
    # finding beside it still neither fails the check nor asks for a correction.
    ruled_out = judgment("conflicting", reason="The person asked for no notes about limits.")
    _, state, calls = check([narrative_review(requested_content=LAYOUT, information_limits=ruled_out)])
    assert (state["status"], state["corrections"]) == ("complete", 0)
    assert state["requirements_set_aside"] == ["information_limits"]
    assert [stage for stage, _ in calls] == ["completeness_check"]
    # Asked how each requirement was met (0.261.555), the check says a layout finding was not
    # met. It is never a gap the answer stated, so it never sends the turn back to gather.
    reply = json.dumps({"requirements": {
        "requested_content": {**LAYOUT, "met_by": "not_met", "gap_kind": ""},
        "supported_claims": {**judgment(), "met_by": "answer", "gap_kind": ""},
        "information_limits": {**judgment(), "met_by": "answer", "gap_kind": ""},
    }})
    _, state, calls = check([reply], policy={STATED_GAPS_POLICY_KEY: True})
    assert (state["status"], state["corrections"]) == ("complete", 0)
    assert [stage for stage, _ in calls] == ["completeness_check"]
    by_id = {item["id"]: item for item in state["requirements"]}
    assert (by_id["requested_content"]["met_by"], by_id["requested_content"]["aspect"]) == (
        "not_met", PRESENTATION_ASPECT,
    )
    assert stated_gap_requirements(state) == []


def test_a_judgment_without_an_aspect_is_sent_back_once_with_its_fields_named():
    unmarked = json.loads(narrative_review(requested_content=LAYOUT))
    del unmarked["requirements"]["requested_content"]["aspect"]
    diagnostics = []
    value, state, calls = check(
        [json.dumps(unmarked), narrative_review(requested_content=LAYOUT)], diagnostics=diagnostics,
    )
    assert value == ANSWER and state["status"] == "complete"
    assert (state["report_repairs"], state["corrections"]) == (1, 0)
    assert [stage for stage, _ in calls] == ["completeness_check", "completeness_check"]
    assert json.loads(calls[1][1][-1]["content"])["assessment_problem"] == {
        "code": "completeness_report_invalid", "report_rule": "judgment_fields_invalid",
        "judgment_fields": list(JUDGMENT_FIELDS),
    }
    assert "aspect" in JUDGMENT_FIELDS
    assert [item.get("validation_rule") for item in diagnostics] == ["judgment_fields_invalid"]


def test_an_aspect_outside_the_two_is_sent_back_once_with_the_allowed_ones():
    diagnostics = []
    _, state, calls = check([
        narrative_review(requested_content={**LAYOUT, "aspect": "style"}),
        narrative_review(requested_content=LAYOUT),
    ], diagnostics=diagnostics)
    assert state["status"] == "complete" and state["report_repairs"] == 1
    assert json.loads(calls[1][1][-1]["content"])["assessment_problem"] == {
        "code": "completeness_report_invalid", "report_rule": "aspect_invalid",
        "allowed_aspects": ["content", PRESENTATION_ASPECT],
    }
    assert [item.get("validation_rule") for item in diagnostics] == ["aspect_invalid"]


def test_the_review_transport_requires_one_of_the_two_aspects():
    assert REQUIREMENT_ASPECTS == ("content", PRESENTATION_ASPECT)
    previous = [{"id": identifier, "requirement": text} for identifier, text in NARRATIVE_OBLIGATIONS]
    for obligations, review in (
        (previous, narrative_review(requested_content=LAYOUT)),
        ((), discovered_review(ANSWER)),
    ):
        schema = assessment_response_format(obligations, evidence=EVIDENCE)["json_schema"]["schema"]
        validator = Draft202012Validator(schema)
        valid = json.loads(review)
        assert not list(validator.iter_errors(valid))
        items = valid["requirements"].values() if obligations else valid["requirements"]
        first = next(iter(items))
        for broken in ({**first, "aspect": "style"}, {k: v for k, v in first.items() if k != "aspect"}):
            first.clear()
            first.update(broken)
            assert list(validator.iter_errors(valid)), broken


def test_a_finding_saved_before_aspects_is_read_as_content():
    # A deterministic finding is the code of a broken format rule and always fails.
    assert fails_content_check("schema_required_field_missing")
    assert fails_content_check({"id": "r1", "status": "missing"})
    assert fails_content_check({"id": "r1", "status": "missing", "aspect": "content"})
    assert not fails_content_check({"id": "r1", "status": "missing", "aspect": PRESENTATION_ASPECT})
    # A check saved by an earlier build has no aspects: its gaps are delivered and named as before.
    _, state, _ = check([discovered_review(ANSWER, messages="missing")], contract=DISCOVERED, max_corrections=0)
    for item in [*state["requirements"], *state["attempts"][-1]["deficiencies"]]:
        item.pop("aspect")
    assert answer_deliverable_with_gaps(state)
    note = unmet_requirements_note([{**public_completeness_report(state), "delivered_with_gaps": True}])
    assert note == (
        UNMET_NOTE_HEADING + "\n- Summarize every message from this week."
        "\n- Separate each subject from its summary as the result lays it out."
    )


def test_the_check_and_its_corrections_are_told_what_an_aspect_is():
    check_policy = " ".join(CHECK_POLICY.split())
    assert "Each value has exactly status, reason, evidence_refs, answer_quote and aspect." in check_policy
    assert (
        'aspect: "presentation" when the requirement, or what is unmet in it, concerns only how the answer '
        "is laid out (separators, punctuation, emphasis, markup, list or table layout), every requested fact "
        "and item is present and supported, and neither the user's own request nor saved_memory asks for "
        'that layout; otherwise "content".'
    ) in check_policy
    assert (
        "Each deficiency's aspect says whether it concerns the answer's content or only its presentation."
        in " ".join(CORRECTION_POLICY.split())
    )


# --- the answer step of a run ----------------------------------------------------------------

def step_review(candidate, *, details="satisfied"):
    return json.dumps({"requirements": [
        {"id": "details", "requirement": "Include status, proposal deadline and response days.",
         "status": details, "reason": "" if details == "satisfied" else "Response days omitted.",
         "evidence_refs": [], "answer_quote": "Evaluation" if details == "satisfied" else "",
         "aspect": "content"},
        {"id": "separator", "requirement": "Separate each label from its value with a dash.",
         "status": "missing", "reason": "Each label is followed by a colon.", "evidence_refs": [],
         "answer_quote": "", "aspect": PRESENTATION_ASPECT},
    ]})


def logged_events(monkeypatch):
    composition = importlib.import_module("functions_orchestration_composition")
    events = []
    original = composition.log_event

    def record(message, *args, **kwargs):
        events.append((message, kwargs.get("extra") or {}))
        return original(message, *args, **kwargs)

    monkeypatch.setattr(composition, "log_event", record)
    return events


def test_the_answer_step_passes_with_a_layout_finding_and_the_reply_says_nothing_of_it(harness, monkeypatch):
    events = logged_events(monkeypatch)
    harness.settings["enable_chat_orchestration_completeness_check"] = True
    answer = "Status: Evaluation. Proposals due: 2027-02-15. Response days: 15."
    harness.create(
        [compose_step()], replies=[answer, step_review(answer)], final_response=input_binding("prepare", "answer"),
    )
    harness.prepare().execute()
    saved = harness.read()
    assert saved["status"] == "completed", saved.get("failure")
    assert answer in saved["message"] and UNMET_NOTE_HEADING not in saved["message"]
    # The answer and one check: no correction was asked for.
    assert len(harness.model_calls) == 2
    [row] = harness.run_store.list_run_steps(harness.run_id, "owner", "conversation-1")
    report = row["task_completeness"]
    assert (report["status"], report["corrections"], report["checks"]) == ("complete", 0, 1)
    assert report.get("delivered_with_gaps") is not True
    assert [(item["id"], item["status"], item["aspect"]) for item in report["requirements"]] == [
        ("details", "satisfied", "content"), ("separator", "missing", PRESENTATION_ASPECT),
    ]
    passed = [extra for message, extra in events if message == PASSED_WITH_LAYOUT_FINDINGS]
    assert len(passed) == 1
    assert (passed[0]["presentation_finding_count"], passed[0]["corrections"], passed[0]["checks"]) == (1, 0, 1)
    # The run's review rows keep each finding's aspect.
    route = importlib.import_module("route_backend_orchestration")
    assert [item["aspect"] for item in route._answer_check_row(row)["requirements"]] == [
        "content", PRESENTATION_ASPECT,
    ]


def test_a_delivered_answer_names_its_content_gap_and_not_its_layout(harness, monkeypatch):
    events = logged_events(monkeypatch)
    harness.settings["enable_chat_orchestration_completeness_check"] = True
    drafts = ["Status: Evaluation.", "Status: Evaluation. Proposals due: 2027-02-15.", "Status: Evaluation, due 2027-02-15."]
    # A correction replies as {"candidate": text} (from 1.0.51).
    harness.create([compose_step()], replies=[
        drafts[0], step_review(drafts[0], details="missing"),
        json.dumps({"candidate": drafts[1]}), step_review(drafts[1], details="missing"),
        json.dumps({"candidate": drafts[2]}), step_review(drafts[2], details="missing"),
    ], final_response=input_binding("prepare", "answer"))
    harness.prepare().execute()
    saved = harness.read()
    assert saved["status"] == "completed", saved.get("failure")
    assert drafts[2] in saved["message"]
    assert UNMET_NOTE_HEADING + "\n- Include status, proposal deadline and response days." in saved["message"]
    assert "dash" not in saved["message"] and "colon" not in saved["message"]
    [row] = harness.run_store.list_run_steps(harness.run_id, "owner", "conversation-1")
    assert row["task_completeness"]["delivered_with_gaps"] is True
    assert not [extra for message, extra in events if message == PASSED_WITH_LAYOUT_FINDINGS]
    delivered = [extra for _, extra in events if "presentation_finding_count" in extra]
    assert delivered and all(extra["presentation_finding_count"] == 1 for extra in delivered)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
