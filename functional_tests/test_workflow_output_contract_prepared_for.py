#!/usr/bin/env python3
# test_workflow_output_contract_prepared_for.py
"""
Functional test for workflow task output written for a file (``prepared_for``).
Version: 1.0.212
Implemented in: 1.0.212

This test ensures that a workflow task's output contract can name the registry file its JSON
output is written for, and that the task is then held to that file's own schema and checks, as a
chat compose step's deck is: the contract is accepted only for a json output of a profile that
reads a structured value and is made from the run's own results; the task is given the profile's
schema; a value the file refuses gets one closed code with the renderer's differences (paths,
rules and measurements, never content), including an image the task was not supplied; the answer
check reads only the fields the schema marks as content; and the runner's task check returns the
differences to the task's model, keeping its corrected deck. With the answer check off, a refused
deck leaves the task invalid with the same code.
"""

import copy
import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.append(str(Path(__file__).resolve().parent))

from test_generated_file_office_bridge import deck_value  # noqa: E402
from test_orchestration_harness_execution import initialized_application  # noqa: E402,F401
from test_support.claim_check_stand_in import call_stage, reply_to_completion  # noqa: E402
from functions_claim_check import answer_content, number_answer  # noqa: E402
from functions_generated_export_registry import get_prepared_slide_deck_schema  # noqa: E402
from functions_workflow_definitions import (  # noqa: E402
    WorkflowDefinitionError,
    normalize_workflow_output_contract,
)
from functions_workflow_validation import (  # noqa: E402
    prepared_content_deficiency,
    validate_workflow_task_output,
    workflow_check_contract,
    workflow_output_contract_instruction,
)


DECK = {"output_format": "pptx", "profile": "prepared_slide_deck_v1"}
DECK_CONTRACT = {"kind": "json", "prepared_for": DECK}


def _deck(change=None):
    value = deck_value()
    if change:
        change(value)
    return value


def _envelope(value):
    return {
        "authoritative_output": "json",
        "outputs": {"json": {"kind": "json", "value": value}},
        "execution": {"status": "succeeded"},
        "validation": {},
    }


def test_the_contract_names_a_registry_file_that_reads_a_structured_value():
    normalized = normalize_workflow_output_contract({"kind": "json", "prepared_for": {"output_format": "pptx", "profile": "prepared_slide_deck_v1"}})
    assert normalized["prepared_for"] == DECK
    # Aliases are stored as the canonical format.
    assert normalize_workflow_output_contract({
        "kind": "json", "prepared_for": {"output_format": "yml", "profile": "structured_value_v1"},
    })["prepared_for"] == {"output_format": "yaml", "profile": "structured_value_v1"}


@pytest.mark.parametrize("contract", [
    {"kind": "text", "prepared_for": DECK},
    {"kind": "json", "schema": {"type": "object"}, "prepared_for": DECK},
    {"kind": "json", "expected_count": 2, "prepared_for": DECK},
    {"kind": "json", "prepared_for": {"output_format": "pptx", "profile": "no_such_profile"}},
    {"kind": "json", "prepared_for": {"output_format": "csv", "profile": "tabular_records_v1"}},
    {"kind": "json", "prepared_for": {"output_format": "pptx", "profile": "assembled_document_v1"}},
    {"kind": "json", "prepared_for": {"output_format": "pptx", "profile": "document_transform_v1"}},
    {"kind": "json", "prepared_for": {"output_format": "pptx"}},
    {"kind": "json", "prepared_for": {**DECK, "title": "Extra"}},
])
def test_contracts_that_cannot_be_written_for_a_file_are_refused(contract):
    with pytest.raises(WorkflowDefinitionError):
        normalize_workflow_output_contract(copy.deepcopy(contract))


def test_the_task_is_given_the_profile_schema_and_told_it_has_no_images():
    instruction = workflow_output_contract_instruction(DECK_CONTRACT)
    assert "prepared content of a pptx file with profile prepared_slide_deck_v1" in instruction
    assert "No images are supplied to this task" in instruction
    assert json.dumps(get_prepared_slide_deck_schema(), ensure_ascii=True) in instruction
    # An open profile has no schema to give, and a format without rich media no image line.
    open_instruction = workflow_output_contract_instruction(
        {"kind": "json", "prepared_for": {"output_format": "json", "profile": "structured_value_v1"}},
    )
    assert "Schema for the complete final value" not in open_instruction
    assert "No images" not in open_instruction


def test_a_deck_the_file_accepts_is_valid():
    validation = validate_workflow_task_output(_envelope(_deck()), DECK_CONTRACT)
    assert validation["status"] == "valid" and validation["eligible"] is True, validation
    assert "prepared_content" not in validation


@pytest.mark.parametrize(("change", "code", "issue"), [
    (lambda deck: deck.update(slide_count=3), "output_profile_count_mismatch",
     {"slide_count_declared": 3, "slides_prepared": 2}),
    (lambda deck: deck["slides"][0].update(layout="odd"), "output_profile_schema_mismatch",
     {"path": ["slides", 0, "layout"], "rule": "enum"}),
    (lambda deck: deck["slides"][0]["shapes"][0]["box"].update(left=12), "output_profile_layout_invalid",
     {"slide_number": 1, "shape_number": 1, "rule": "box_extends_outside_the_slide"}),
    (lambda deck: deck["slides"][0]["shapes"].append({
        "type": "image", "box": {"left": 0.5, "top": 5, "width": 1, "height": 1}, "source": "asset:chart",
    }), "output_profile_schema_mismatch",
     {"path": ["slides", 0, "shapes", 2, "source"], "rule": "image_unavailable", "images_supplied": 0}),
    (lambda deck: deck.update(
        slides=[copy.deepcopy(deck["slides"][1]) for _ in range(201)], slide_count=201,
    ), "output_profile_limit_exceeded", {"rule": "slides_over_limit", "slide_limit": 200, "slides_prepared": 201}),
])
def test_a_deck_the_file_refuses_gets_a_closed_code_and_the_differences(change, code, issue):
    value = _deck(change)
    validation = validate_workflow_task_output(_envelope(value), DECK_CONTRACT)
    assert validation["status"] == "invalid" and validation["eligible"] is False
    assert validation["reason_codes"] == [code], validation
    found = validation["prepared_content"]
    assert found["code"] == code
    assert len(found["issues"]) <= 8
    assert any(all(item.get(key) == expected for key, expected in issue.items()) for item in found["issues"]), found
    # Differences name places, rules and measurements, never the deck's words.
    words = json.dumps(found)
    for text in ("First prepared slide", "Literal <&> text", "Prepared notes."):
        assert text not in words
    assert prepared_content_deficiency(DECK, value) == found


def test_the_answer_check_reads_only_the_fields_the_schema_marks_as_content():
    contract = workflow_check_contract(DECK_CONTRACT)
    assert contract["schema"] == get_prepared_slide_deck_schema()
    units, _marked = number_answer(json.dumps(_deck()), json_text=True, content=answer_content(contract))
    texts = [unit["text"] for unit in units]
    assert "First prepared slide" in texts and "First finding" in texts
    # Measurements, counts and the schema version are not claims.
    assert not {"0.5", "1.5", "2", "wide", "prepared_slide_deck_v1", "title_and_content"} & set(texts), texts
    # A contract with an authored schema and no content marks is read whole, as before.
    plain = workflow_check_contract({"kind": "json", "schema": {"type": "object"}})
    assert answer_content(plain) is None


def test_with_the_answer_check_off_a_refused_deck_leaves_the_task_invalid():
    # The runner sets the task's status from this report when no check runs (task status
    # "invalid", error "Output requirements were not met: <code>."), so the file task after it
    # does not run and its file is reported as not delivered.
    validation = validate_workflow_task_output(_envelope(_deck(lambda deck: deck.update(slide_count=3))), DECK_CONTRACT)
    assert validation["status"] == "invalid"
    assert validation["reason_codes"] == ["output_profile_count_mismatch"]


def test_the_task_check_returns_the_differences_and_keeps_the_corrected_deck(initialized_application, monkeypatch):
    runner = importlib.import_module("functions_workflow_runner")
    results = importlib.import_module("functions_workflow_results")
    invalid = _deck(lambda deck: deck.update(slide_count=3))
    valid = _deck()
    calls = []

    def completion(**kwargs):
        calls.append(kwargs)
        stage = call_stage(kwargs)
        content = reply_to_completion(kwargs, verdict="supports") if stage else json.dumps(valid)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))], usage=None)

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=completion)))
    monkeypatch.setattr(runner, "_resolve_model_workflow_client", lambda *args: (client, "gpt-4o", "aoai"))
    monkeypatch.setattr(runner, "_raise_if_workflow_run_cancelled", lambda *args: None)
    workflow = {"id": "wf", "user_id": "owner", "definition_version": 2}
    task = {
        "id": "task", "type": "instructions", "instructions": "Make a two-slide deck of the findings.",
        "output_contract": copy.deepcopy(DECK_CONTRACT),
    }
    result = {"reply": json.dumps(invalid), "authoritative_result": {"kind": "json", "value": invalid},
              "agent_citations": [{"function_result": valid, "_verification_evidence": valid,
                                   "evidence_truncated": False, "success": True}]}
    envelope = results.build_workflow_task_result(result, workflow=workflow, run_id="run", task=task)
    updated, checked = runner._check_workflow_completeness(
        result, envelope, workflow=workflow, task=task, settings={}, run_id="run", durable=None, unit_key="task",
    )

    corrections = [call for call in calls if not call_stage(call)]
    assert len(corrections) == 1
    request = corrections[0]["messages"][-1]["content"]
    # The deck's author is told what the file refused, with the differences, as a chat step is.
    assert "output_profile_count_mismatch" in request
    assert '"slide_count_declared":3' in request.replace(' ', '')
    assert checked["task_completeness"]["status"] == "complete", checked["task_completeness"]
    assert json.loads(updated["reply"]) == valid
    assert checked["outputs"]["json"]["value"] == valid


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
