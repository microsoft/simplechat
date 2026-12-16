#!/usr/bin/env python3
# test_orchestration_run25_person_request.py
"""
Functional test for the person's own words reaching the answer step and its check.
Version: 1.0.262
Implemented in: 1.0.262

This test ensures that a follow-up's answer step, and the check of its answer, are given the
person's own message and, beside it, the app's reading of it where the two differ (run 25,
ARMY-07 turn 3: "both" had been read as two links of one layout, and the check was given that
reading as if the person had written it); that a request nothing was resolved for, and one the
person changed in the plan editor, stay one text; and that a difference with the run's record
is the server's own sentence about a step of it, never the plan's description of what the step
was to deliver (FDA-05 turn 3). In the full turns the models are the only stubs.
"""

import importlib
import json
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401 (fixtures)
from test_support.app_stubs import APP_ROOT  # noqa: E402
from test_support.orchestration_harness_execution import compose_step, input_binding  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

claims = importlib.import_module("functions_claim_check")

READING = "Check the two links in the revised second layout against the exclusion areas."
ANSWER = "Neither layout crosses an exclusion area."


def _run_turn(harness, **turn_updates):
    """One full turn with one answer step; returns the answer step's messages and the check's calls."""
    harness.settings["enable_chat_orchestration_completeness_check"] = True
    harness.create(
        [compose_step("write")], replies=[ANSWER] * 6, final_response=input_binding("write", "answer"), **turn_updates,
    )
    harness.prepare().execute()
    written = harness.model_calls[0]["messages"]
    checked = [
        (call["messages"][0]["content"], json.loads(call["messages"][-1]["content"])) for call in harness.claim_calls
    ]
    return written, checked


def _items_call(checked):
    return next((policy, payload) for policy, payload in checked if policy.startswith(claims.ITEMS_POLICY))


def _labels_call(checked):
    return next((policy, payload) for policy, payload in checked if policy.startswith(claims.LABEL_POLICY))


# --- the person's words and the reading of them ------------------------------------------------

def test_a_follow_up_gives_both_texts_to_the_answer_step_and_its_check(harness):
    written, checked = _run_turn(
        harness, resolved_message=READING, request_resolution={"resolved_message": READING},
    )
    said = harness.turn["content"]
    payload = json.loads(written[-1]["content"])
    assert (payload["request"], payload["request_reading"]) == (said, READING)
    assert any("request_reading is the app's reading" in message["content"] for message in written[:-1])
    for policy, sent in (_items_call(checked), _labels_call(checked)):
        assert policy.endswith(claims.REQUEST_READING_POLICY)
        assert sent["request_reading"] == READING
        # The items' request is the person's own message, with its parts marked.
        assert said.split()[0] in sent["request"] and READING not in sent["request"]


def test_a_request_nothing_was_resolved_for_is_one_text(harness):
    said = harness.turn["content"]
    written, checked = _run_turn(harness, request_resolution={"resolved_message": said})
    payload = json.loads(written[-1]["content"])
    assert payload["request"] == said and "request_reading" not in payload
    assert not any("request_reading" in message["content"] for message in written)
    items_policy, items = _items_call(checked)
    labels_policy, labels = _labels_call(checked)
    assert items_policy == claims.ITEMS_POLICY and labels_policy == claims.LABEL_POLICY
    assert "request_reading" not in items and "request_reading" not in labels


def test_a_request_the_person_changed_in_the_plan_editor_is_the_approved_one(harness):
    """The edit is the person's later instruction: the first message alone would lose it."""
    changed = "Check both layouts, and write the result in Spanish."
    written, checked = _run_turn(
        harness, resolved_message=changed, request_resolution={"resolved_message": READING},
    )
    payload = json.loads(written[-1]["content"])
    _policy, items = _items_call(checked)
    assert payload["request"] == changed and "request_reading" not in payload
    assert "request_reading" not in items


def test_an_accepted_answer_is_part_of_both_texts(initialized_application):  # noqa: F811
    executor = importlib.import_module("functions_orchestration_executor")
    composition = importlib.import_module("functions_orchestration_composition")
    context = executor.RunContext(
        run_id="r", plan_id="p", conversation_id="c", user_id="u", user_message="Check both.",
        resolved_message=READING, request_resolution={"resolved_message": READING},
        answered_questions=[{"action": "accept", "question": "Which areas?", "answer": {"areas": "All"}}],
    )
    texts = composition._request_texts(context, "approved_request")
    assert texts["approved_request"].startswith("Check both.") and '"areas": "All"' in texts["approved_request"]
    assert texts["request_reading"].startswith(READING) and '"areas": "All"' in texts["request_reading"]


# --- what a difference says the run's record shows ----------------------------------------------

RECORD = {
    "steps": [
        {"step_id": "gather", "title": "Read the reports", "state": "completed"},
        {"step_id": "draw", "title": "Draw the comparison", "state": "this_step",
         "reads": [{"earlier_turn_result": True}, {"earlier_turn_result": True}]},
        {"step_id": "save", "title": "Save the register", "state": "runs_before_delivery",
         "makes_file": {"file_name": "register.csv", "output_format": "csv"}},
        {"step_id": "old", "title": "Old step", "state": "failed"},
    ],
    "files": [{"file_name": "register.csv", "output_format": "csv", "made_by": "save"}],
}


@pytest.mark.parametrize("step_id, field, shown", [
    ("gather", "state", 'the step "Read the reports" completed'),
    ("old", "state", 'the step "Old step" did not complete'),
    ("draw", "reads", 'the step "Draw the comparison" reads 2 earlier results'),
    ("gather", "reads", 'the step "Read the reports" reads no earlier result'),
    ("save", "makes_file", 'the step "Save the register" makes the file "register.csv"'),
    ("draw", "makes_file", 'the step "Draw the comparison" makes no file'),
    ("", "files", 'the files delivered are "register.csv"'),
    ("nowhere", "state", None), ("", "state", None), ("gather", "", None), ("gather", "delivers", None), (None, None, None),
])
def test_what_the_record_shows_is_written_from_its_typed_values(step_id, field, shown):
    said = claims.record_shows(RECORD, step_id, field)
    assert said == shown


def _verdict(**fields):
    reply = json.dumps({"verdicts": {"u1": {
        "verdict": "contradicts", "piece": claims.RUN_RECORD_PIECE, "wording": "delivers (a chart of the rates)", **fields,
    }}})
    return claims.normalize_verdicts(
        reply, ["u1"], [claims.RUN_RECORD_PIECE], record_pieces=[claims.RUN_RECORD_PIECE], run_record=RECORD,
    )["u1"]


def test_a_difference_with_the_record_is_the_servers_sentence():
    """FDA-05 turn 3: the note quoted what the plan meant to deliver as what the record shows."""
    verdict = _verdict(record_step="draw", record_field="makes_file")
    claim = {"id": "u1", "units": ["u1"], "text": "The chart was saved as a file.", "kind": claims.WORK,
             "addresses": [], "rests_on": []}
    outcomes = claims.decide([claim], [{"u1": verdict}], {}, basis="sources")
    [finding] = claims.claim_findings([claim], outcomes, [], set())
    line = claims.difference_line(finding)
    assert line == (
        'The answer says "The chart was saved as a file."; this run\'s record shows '
        'the step "Draw the comparison" makes no file.'
    )


def test_a_contradiction_that_names_nothing_of_the_record_is_silent():
    unnamed = _verdict()
    unknown = _verdict(record_step="nowhere", record_field="state")
    assert unnamed == unknown == {"verdict": "silent", "piece": "", "wording": ""}


def test_only_a_call_that_holds_the_record_asks_for_its_step_and_field():
    def properties(*arguments):
        schema = claims.verdicts_response_format(["u1"], ["run_record"], *arguments)["json_schema"]["schema"]
        return schema["$defs"]["verdict"]["properties"]

    with_record = properties((), (), ["gather", "draw"])
    without = properties()
    assert with_record["record_step"]["enum"] == ["", "gather", "draw"]
    assert with_record["record_field"]["enum"] == ["", *claims.RECORD_FIELDS]
    assert "record_step" not in without and "record_field" not in without


def test_the_record_holds_no_description_of_what_the_plan_intended(initialized_application):  # noqa: F811
    composition = importlib.import_module("functions_orchestration_composition")
    step = {"step_id": "draw", "capability_id": "compose", "title": "Draw the comparison", "enabled": True,
            "deliverable_context": [{"id": "d1", "relation": "delivers", "kind": "chart", "description": "A rate chart"}]}
    context = SimpleNamespace(
        plan_steps=[step], task_results={}, failures=[], artifacts=[], user_request="Draw it.",
    )
    record = composition._run_record(step, context)
    scope = composition._claim_scope(step, context)
    assert "A rate chart" not in json.dumps(record)
    # The plan's deliverables are still given to the check, as what they are.
    assert scope["this_step_delivers"][0]["description"] == "A rate chart"


if __name__ == "__main__":
    sys.exit(pytest.main([os.path.abspath(__file__), "-q"]))
