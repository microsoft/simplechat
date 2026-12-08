#!/usr/bin/env python3
# test_orchestration_completed_work_answer.py
"""
Functional test for the answer a turn gives from its completed work when a file cannot be made.
Version: 0.261.552
Implemented in: 0.261.549

This test ensures that a failed attempt in which only a file could not be made is followed
by a plan the server derives from it: every completed step unchanged, the steps that did not
complete turned off, and one step that writes the file's content as the reply; that the
derived plan is the same every time and passes the checks a saved plan gets; that it is
never derived for a plan that writes its own answer, for a failed calculation, or for an
attempt that is itself such a continuation; that the server takes it when the same plan
again would stall or repeat; and that the reply says the file could not be created.
"""

import importlib
import json
import os
import sys
from copy import copy, deepcopy

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from test_orchestration_deliverables import _claim_retry, _create, _deliverable  # noqa: E402
from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401
from test_support.orchestration_harness_execution import compose_step, input_binding, render_step  # noqa: E402

schema = importlib.import_module("functions_orchestration_schema")
checkpoints = importlib.import_module("functions_orchestration_checkpoints")

MODEL = {
    "effective_revision": "rev-1", "group_id": None, "label": "model-a", "profile_id": "model-a",
    "profile_revision": "rev-1", "reason": "General answering",
    "required_capabilities": ["generatesText", "processesText"],
    "selection": {
        "model_deployment": "model-a", "model_endpoint_id": "endpoint-1", "model_id": "model-1",
        "model_provider": "aoai", "model_scope_id": "global", "model_scope_type": "global",
    },
    "task": "data_analysis",
}


def _binding(step_id, output_name):
    return {"existing_result": None, "output_name": output_name, "step_id": step_id,
            "version": "orchestration-input-binding-v1"}


def _gather():
    return {
        "step_id": "find_telemetry", "capability_id": "document_search", "title": "Find the telemetry",
        "rationale": "The selected file holds the pass.", "role": "gather", "enabled": True, "optional": False,
        "status": "pending", "estimated_cost": "low", "depends_on": [], "inputs": {},
        "outputs": [{"kind": "structured-v1", "name": "prepared"}],
        "arguments": {"query": "last pass voltage and state of charge", "document_ids": ["doc-1"]},
    }


def _deck_content():
    return {
        "step_id": "prepare_deck", "capability_id": "compose", "title": "Prepare the deck",
        "rationale": "The deck presents the figures.", "role": "reason", "enabled": True, "optional": False,
        "status": "pending", "estimated_cost": "low", "depends_on": ["find_telemetry"],
        "inputs": {"telemetry": {"allow_partial": False, "binding": _binding("find_telemetry", "prepared")}},
        "outputs": [{"kind": "structured-v1", "name": "deck", "profile": "prepared_slide_deck_v1"}],
        "arguments": {
            "content_intent": "substantive", "instruction": "Create a three-slide deck from the telemetry.",
            "knowledge_basis": "sources", "response_policy": "complete_inputs",
        },
        "model_binding": deepcopy(MODEL), "model_task": "data_analysis",
    }


def _deck_file():
    return {
        "step_id": "render_deck", "capability_id": "render_file", "title": "Render the deck",
        "rationale": "The deck is a PowerPoint file.", "role": "render", "enabled": True, "optional": False,
        "status": "pending", "estimated_cost": "low", "depends_on": ["prepare_deck"],
        "inputs": {"source": {"allow_partial": True, "binding": _binding("prepare_deck", "deck")}},
        "outputs": [], "delivers": ["power_deck"],
        "arguments": {
            "file_name": "Power.pptx", "options": {}, "output_format": "pptx", "profile": "prepared_slide_deck_v1",
        },
    }


def _plan(*steps):
    return {
        "kind": "plan", "planner_contract_version": 2, "plan_id": "plan-1", "run_id": "run-1",
        "status": "approved", "approval": {"mode": "auto", "state": "approved"},
        "deliverables": [{
            "id": "power_deck", "kind": "file", "format": "pptx", "requested": "explicit", "status": "planned",
            "description": "Three-slide deck with the last pass's voltage and drain rate.",
        }],
        "steps": [deepcopy(step) for step in steps],
    }


def _file_plan():
    return _plan(_gather(), _deck_content(), _deck_file())


def test_a_file_that_could_not_be_made_is_answered_from_the_completed_work():
    approved = _file_plan()
    plan = schema.completed_work_answer_plan(approved, retained={"find_telemetry"})
    assert plan is not None
    by_id = {step["step_id"]: step for step in plan["steps"]}
    # Every completed step is exactly as it was approved; the steps that did not complete are left out.
    assert by_id["find_telemetry"] == approved["steps"][0]
    assert list(by_id) == ["find_telemetry", schema.COMPLETED_WORK_ANSWER_ID]
    answer = by_id[schema.COMPLETED_WORK_ANSWER_ID]
    # It reads what the content step read, with the model that step was given, and writes the reply.
    assert answer["capability_id"] == "compose" and answer["enabled"] is True
    assert answer["inputs"] == approved["steps"][1]["inputs"]
    assert answer["depends_on"] == ["find_telemetry"]
    assert answer["model_binding"] == MODEL and answer["model_task"] == "data_analysis"
    assert answer["outputs"] == [{"kind": "markdown-v1", "name": "answer"}]
    assert answer["arguments"]["knowledge_basis"] == "sources"
    assert "could not be created" in answer["arguments"]["instruction"]
    assert "Three-slide deck with the last pass's voltage and drain rate." in answer["arguments"]["instruction"]
    assert plan["final_response"] == _binding(schema.COMPLETED_WORK_ANSWER_ID, "answer")
    # The file has no step left to make it, so it is no longer planned; it is kept to be stated.
    assert {item["id"]: item["kind"] for item in plan["deliverables"]} == {schema.COMPLETED_WORK_ANSWER_ID: "answer"}
    assert plan["undelivered_files"] == [{
        "id": "power_deck", "description": "Three-slide deck with the last pass's voltage and drain rate.",
    }]
    assert [item.get("source_step_id") for item in plan["outputs"]] == [
        None, "find_telemetry", schema.COMPLETED_WORK_ANSWER_ID,
    ]
    assert plan["approval"] == approved["approval"]
    # Derived from the approved plan alone: the same attempt always gives the same plan, which
    # is what lets the continuation be checked against its parent.
    assert schema.completed_work_answer_plan(approved, retained={"find_telemetry"}) == plan
    assert checkpoints.effective_plan(plan) != checkpoints.effective_plan(approved)
    # The approved plan is not changed.
    assert approved == _file_plan()
    # A saved plan with no further edit passes the same checks again.
    assert schema.apply_plan_edits(deepcopy(plan), {})["steps"] == plan["steps"]


def test_a_file_refused_at_rendering_is_answered_from_its_prepared_content():
    content = _deck_content()
    content["outputs"] = [{"kind": "markdown-v1", "name": "report"}]
    render = _deck_file()
    render["inputs"]["source"]["binding"] = _binding("prepare_deck", "report")
    render["arguments"] = {"file_name": "Report.pdf", "options": {}, "output_format": "pdf", "profile": "prepared_report_v1"}
    approved = _plan(_gather(), content, render)
    approved["deliverables"][0]["format"] = "pdf"
    plan = schema.completed_work_answer_plan(approved, retained={"find_telemetry", "prepare_deck"})
    assert plan is not None
    answer = next(step for step in plan["steps"] if step["step_id"] == schema.COMPLETED_WORK_ANSWER_ID)
    assert answer["inputs"] == {
        "prepared_content": {"allow_partial": False, "binding": _binding("prepare_deck", "report")},
    }
    assert answer["depends_on"] == ["prepare_deck"]
    # The prepared content is kept and read; only the file step is left out.
    assert [step["step_id"] for step in plan["steps"]] == [
        "find_telemetry", "prepare_deck", schema.COMPLETED_WORK_ANSWER_ID,
    ]


def test_it_is_not_derived_where_the_failure_is_not_a_file():
    derive = schema.completed_work_answer_plan
    # Nothing left to do, or the gathering itself did not complete.
    assert derive(_file_plan(), retained={"find_telemetry", "prepare_deck", "render_deck"}) is None
    assert derive(_file_plan(), retained=set()) is None
    # A plan that writes an answer of its own: delivered already, or failed in its reasoning.
    answered = _file_plan()
    answered["final_response"] = _binding("prepare_deck", "deck")
    assert derive(answered, retained={"find_telemetry"}) is None
    # A step that is neither file content nor a file, such as a calculation, did not complete.
    calculation = _gather()
    calculation.update(step_id="calculate", capability_id="tabular_analyze")
    content = _deck_content()
    content["depends_on"], content["inputs"] = ["calculate"], {
        "figures": {"allow_partial": False, "binding": _binding("calculate", "prepared")},
    }
    assert derive(_plan(_gather(), calculation, content, _deck_file()), retained={"find_telemetry"}) is None
    # Two content steps: one at a time.
    second, second_file = _deck_content(), _deck_file()
    second["step_id"], second_file["step_id"] = "prepare_second", "render_second"
    second_file["inputs"]["source"]["binding"] = _binding("prepare_second", "deck")
    assert derive(
        _plan(_gather(), _deck_content(), _deck_file(), second, second_file), retained={"find_telemetry"},
    ) is None
    # A complete export of records is not rewritten as prose.
    records = _deck_content()
    records["arguments"]["tabular_requirement"] = {"mode": "complete_records", "document_ids": ["doc-1"]}
    assert derive(_plan(_gather(), records, _deck_file()), retained={"find_telemetry"}) is None
    # It is never derived from a plan that is already one.
    plan = derive(_file_plan(), retained={"find_telemetry"})
    assert derive(plan, retained={"find_telemetry"}) is None


def _attempt(run_id, attempt_index, retry_of=None):
    return {
        "id": run_id, "status": "failed", "attempt_index": attempt_index,
        **({"retry_of_run_id": retry_of} if retry_of else {}),
        "plan": {"steps": [
            {"step_id": "prepare_deck", "capability_id": "compose"},
            {"step_id": "render_deck", "capability_id": "render_file"},
        ]},
        "execution_steps": [
            {"step_id": "prepare_deck", "status": "failed", "failure": {"code": "completeness_incomplete"}},
            {"step_id": "render_deck", "status": "skipped", "failure": {"code": "dependency_unavailable"}},
        ],
    }


def test_the_server_answers_from_the_completed_work_when_the_same_plan_would_stall():
    progress = importlib.import_module("functions_orchestration_progress")
    settings = {progress.REACTIVE_LOOP_SETTING: True}
    retry = {"eligible": True, "requires_confirmation": False, "retry_step_ids": ["prepare_deck", "render_deck"]}
    first, second = _attempt("run-1", 1), _attempt("run-2", 2, retry_of="run-1")
    # The first failure is tried again as before.
    decision, reason = progress.automatic_continuation(first, {**retry, "can_use_available_information": True}, settings)
    assert reason is None and decision["kind"] == "retry"
    # The same failure again: with nothing else to do, a stall, as before.
    assert progress.automatic_continuation(second, retry, settings, parent=first) == (None, progress.OUTCOME_STALLED)
    # Where the server can answer from what the attempt completed, that is the next attempt.
    decision, reason = progress.automatic_continuation(
        second, {**retry, "can_use_available_information": True}, settings, parent=first,
    )
    assert reason is None
    assert decision == {
        "kind": "available_information", "recovery": progress.RECOVERY_CONTINUE_AVAILABLE,
        "round": 2, "round_limit": 2,
    }
    # A step that says the same request repeats its failure is answered the same way at once.
    repeating = _attempt("run-1", 1)
    repeating["execution_steps"][0]["failure"]["repeats_on_retry"] = True
    decision, reason = progress.automatic_continuation(
        repeating, {**retry, "can_use_available_information": True}, settings,
    )
    assert reason is None and decision["kind"] == "available_information" and decision["round"] == 1
    assert progress.automatic_continuation(repeating, retry, settings) == (None, "repeats")
    # The round limit still ends the turn.
    third = _attempt("run-3", 3, retry_of="run-2")
    assert progress.automatic_continuation(
        third, {**retry, "can_use_available_information": True}, settings, parent=second,
    ) == (None, progress.OUTCOME_ROUND_LIMIT)


def test_the_reply_says_the_file_could_not_be_created():
    deliverables = importlib.import_module("functions_orchestration_deliverables")
    plan = schema.completed_work_answer_plan(_file_plan(), retained={"find_telemetry"})
    statuses = {"find_telemetry": "completed", schema.COMPLETED_WORK_ANSWER_ID: "completed"}
    assert deliverables.delivery_notes(plan, statuses) == (
        "Delivery notes:\n- Not delivered: Three-slide deck with the last pass's voltage and drain rate. "
        "The file could not be created."
    )
    # A step a person turned off is still described as that.
    edited = schema.apply_plan_edits(_file_plan(), {"disabled_step_ids": ["render_deck"]})
    assert "Its step was turned off." in deliverables.delivery_notes(edited, {"find_telemetry": "completed"})


def test_the_continuation_is_derived_only_from_a_failed_attempt_that_is_not_one_itself():
    recovery = importlib.import_module("functions_orchestration_recovery")
    with open(os.path.join(str(APP_ROOT), "functions_orchestration_recovery.py"), encoding="utf-8") as source_file:
        source = source_file.read()
    derived = source[source.index("def _completed_work_continuation_plan(record):"):]
    derived = derived[:derived.index("def _partial_input_continuation_plan(record):")]
    assert "record.get('status') != 'failed' or record.get('available_information_continuation') is True" in derived
    assert "completeness.require_readable(" in derived
    # The plan a continuation is checked against is the one derived from its parent.
    chooser = source[source.index("def _available_information_continuation_plan(record):"):]
    chooser = chooser[:chooser.index("def revision_basis(record):")]
    # From 0.261.552 the server's plan passes the check every successor plan passes, and the
    # planner's saved revision follows where the server has none.
    assert "record, _partial_input_continuation_plan(record) or _completed_work_continuation_plan(record)," in chooser
    assert "return _checked_successor(" in chooser and "or _planner_revised_continuation_plan(record)" in chooser
    assert "expected_plan = _available_information_continuation_plan(parent) if available_information" in source
    assert recovery._completed_work_continuation_plan({"status": "completed", "plan": _file_plan()}) is None
    assert recovery._completed_work_continuation_plan({
        "status": "failed", "available_information_continuation": True, "plan": _file_plan(),
    }) is None


FACTS = "The last pass ran 20 minutes. Voltage fell from 28.2 V to 25.2 V, a drain of 0.15 V per minute."
REPLY = "The deck could not be created. " + FACTS


def test_a_turn_whose_deck_cannot_be_prepared_still_answers(harness):
    """The whole path with the real services: the failed attempt, its continuation, the reply."""
    facts = compose_step("facts")
    facts["arguments"] = {"instruction": "State the last pass's figures.", "knowledge_basis": "general_knowledge"}
    deck = compose_step(
        "deck", inputs={"facts": {"binding": input_binding("facts"), "allow_partial": False}},
        outputs=[{"name": "deck", "kind": "structured-v1", "profile": "prepared_slide_deck_v1"}],
    )
    deck["arguments"] = {"instruction": "Prepare a one-slide deck of the figures.", "knowledge_basis": "sources"}
    render = render_step("slides", "pptx", source="deck", output="deck", profile="prepared_slide_deck_v1")
    # A shape kind the deck does not have, on every try: the content never passes its format check.
    refused = json.dumps({"deck": {
        "schema_version": "prepared_slide_deck_v1", "slide_count": 1, "slides": [{
            "layout": "title_and_content", "title": "Power", "shapes": [{
                "type": "chart", "box": {"left": 1, "top": 2, "width": 3, "height": 2},
            }],
        }],
    }})
    _create(harness, {
        "deliverables": [_deliverable("slides_file", "file", "One-slide deck of the pass figures", format="pptx")],
        "steps": [facts, deck, {**render, "delivers": ["slides_file"]}],
    }, replies=[FACTS] + [refused] * 12)

    execution = harness.prepare()
    execution.execute()
    parent = harness.read()
    assert parent["status"] == "failed"
    statuses = {step["step_id"]: step["status"] for step in parent["execution_steps"]}
    assert (statuses["facts"], statuses["deck"]) == ("completed", "failed")
    projection = harness.recovery.recovery_projection(parent)
    assert projection["can_use_available_information"] is True

    authorize = lambda: harness.bootstrap.read_owned_conversation("owner", "conversation-1")
    probe = copy(execution.context)
    probe.result_service = harness.services().results
    child = harness.recovery.prepare_retry(
        "run-1", "owner", {
            "conversation_id": "conversation-1", "submission_id": "answer-from-completed-work",
            "expected_version": parent["recovery_version"], "use_available_information": True,
        },
        authorize=authorize, message_container=harness.messages,
        validate=lambda record: harness.recovery.validate_resume(
            record, probe, harness.settings, authorize, source_run_id=record["id"],
        ),
    )
    assert child["available_information_continuation"] is True
    assert child["retry_reused_step_ids"] == ["facts"]
    assert [step["step_id"] for step in child["plan"]["steps"]] == ["facts", schema.COMPLETED_WORK_ANSWER_ID]
    # The approved plan of the failed attempt is not changed.
    assert harness.read()["plan"] == parent["plan"]

    calls = len(harness.model_calls)
    harness.replies = [REPLY]
    resumed = _claim_retry(harness, child)
    resumed.execute()
    saved = harness.recovery._owned(child["id"], "owner", "conversation-1", authorize)
    assert saved["status"] == "completed", saved.get("failure")
    # One model call: the completed step is reused, not run again.
    assert len(harness.model_calls) == calls + 1
    assert saved["message"].startswith(REPLY)
    assert "- Not delivered: One-slide deck of the pass figures. The file could not be created." in saved["message"]
    # A continuation is not followed by another of its kind.
    assert harness.recovery._completed_work_continuation_plan(saved) is None


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
