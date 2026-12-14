#!/usr/bin/env python3
# test_workflow_handoff_file_outputs.py
"""
Functional test for the files a workflow hand-off makes.
Version: 1.0.212
Implemented in: 1.0.210

This test ensures that a hand-off blueprint's ``outputs`` build a file task per file, after the
report: a file whose profile reads records is made from the collected reviews; a text file is
written by its own paged task over the reviews; a structured value is written from the report.
The draft service saves the result (so the flow compiler accepts every file task), and refuses,
with typed codes that name what is accepted, a profile a hand-off cannot make, a written file
without instructions, a records file with instructions, and outputs that need more tasks than
workflows here may have. The run's admissions for files come out of the reserve, so the largest
hand-off covers as many documents as before.
"""

import copy
import sys
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).resolve().parent))

from test_workflow_handoff_builder import (  # noqa: E402
    BUILDER_MODULE,
    DOC_HANDLES,
    DOCS,
    _dry_run,
)
from test_workflow_draft_service import DraftHarness  # noqa: E402


OUTPUTS = [
    {
        "deliverable": "memo", "description": "Internal memo on the findings", "output_format": "docx",
        "profile": "prepared_report_v1", "title": "Findings memo",
        "instructions": "Write an internal memo of the findings, with one section per document.",
    },
    {
        "deliverable": "tracker", "description": "Project tracker", "output_format": "csv",
        "profile": "exact_tabular_records_v1",
    },
    {
        "deliverable": "facts", "description": "Key facts as JSON", "output_format": "json",
        "profile": "structured_value_v1",
        "instructions": "Return the key facts from the report as one JSON object.",
    },
]
WITH_OUTPUTS = {**DOCS, "outputs": OUTPUTS}


@pytest.fixture
def harness():
    return DraftHarness()


def _codes(result):
    return [error["code"] for error in result["errors"]]


def test_outputs_build_file_tasks_after_the_report(harness):
    result = _dry_run(harness, WITH_OUTPUTS, DOC_HANDLES)
    assert result["ok"] is True, result["errors"]
    workflow = result["workflow"]
    tasks = {task["id"]: task for task in workflow["tasks"]}
    files = [task for task in workflow["tasks"] if task.get("file_output")]
    assert [task["file_output"]["output_format"] for task in files] == ["docx", "csv", "json"]
    assert [task["file_output"]["deliverable"] for task in files] == [
        {"id": "memo", "description": "Internal memo on the findings"},
        {"id": "tracker", "description": "Project tracker"},
        {"id": "facts", "description": "Key facts as JSON"},
    ]
    assert files[0]["file_output"]["title"] == "Findings memo"

    nodes = [node["id"] for node in workflow["flow"]["nodes"]]
    assert nodes == [
        "each", "collect", "output-1-content", "report-node",
        "output-1-file", "output-2-file", "output-3-content", "output-3-file",
    ], nodes
    by_node = {node["id"]: node for node in workflow["flow"]["nodes"]}

    memo_content = tasks[by_node["output-1-content"]["task_id"]]
    assert memo_content["input_processing"] == "saved_record_report"
    assert memo_content["output_contract"]["kind"] == "text"
    assert memo_content["inputs"][0]["source"]["node_id"] == "collect"

    tracker_file = tasks[by_node["output-2-file"]["task_id"]]
    assert tracker_file["inputs"][0]["source"] == {
        "kind": "node_output", "node_id": "collect", "output": "records", "scope": "current",
    }
    facts_content = tasks[by_node["output-3-content"]["task_id"]]
    assert facts_content["inputs"][0]["source"]["node_id"] == "report-node"
    # Written for its file (from 1.0.212): the profile's own schema and checks, not an authored one.
    assert facts_content["output_contract"] == {
        "kind": "json", "require_complete_coverage": False, "allow_partial": False,
        "prepared_for": {"output_format": "json", "profile": "structured_value_v1"},
    }
    # The workflow's own output is still the report.
    assert workflow["flow"]["outputs"][0]["source"]["node_id"] == "report-node"


# The run-23 four-file request: two Word documents, an Excel workbook and a Markdown file.
RUN23_OUTPUTS = [
    {"deliverable": "summary", "description": "Summary report", "output_format": "docx",
     "profile": "prepared_report_v1", "instructions": "Write a summary report of the reviews."},
    {"deliverable": "risks", "description": "Risk memo", "output_format": "docx",
     "profile": "prepared_report_v1", "instructions": "Write a memo of the risks the reviews found."},
    {"deliverable": "tracker", "description": "Review tracker", "output_format": "xlsx",
     "profile": "exact_tabular_workbook_v1"},
    {"deliverable": "notes", "description": "Reviewer notes", "output_format": "md",
     "profile": "prepared_text_v1", "instructions": "Write short reviewer notes in Markdown."},
]


def test_every_output_task_and_only_those_are_on_the_file_branch(harness):
    """A failed output task costs only its file (from 1.0.211): the branch is every output task."""
    from functions_workflow_flow import compile_workflow_flow

    for outputs in (OUTPUTS, RUN23_OUTPUTS):
        result = _dry_run(harness, {**DOCS, "outputs": outputs}, DOC_HANDLES)
        assert result["ok"] is True, result["errors"]
        workflow = result["workflow"]
        compiled = compile_workflow_flow(copy.deepcopy(workflow))
        output_nodes = {node["id"] for node in workflow["flow"]["nodes"] if node["id"].startswith("output-")}
        assert compiled["file_branch"] == output_nodes
        # The item analysis, the Collect and the report are what the run delivers; never on it.
        assert not {"each", "collect", "report-node"} & compiled["file_branch"]
    # The four-file case: three written files with a content task each, and the workbook.
    assert len(output_nodes) == 7


def test_a_hand_off_without_outputs_is_unchanged(harness):
    result = _dry_run(harness, DOCS, DOC_HANDLES)
    assert result["ok"] is True
    assert not any(task.get("file_output") for task in result["workflow"]["tasks"])
    assert len(result["workflow"]["tasks"]) == 2


@pytest.mark.parametrize(("output", "code", "words"), [
    (
        {"deliverable": "memo", "output_format": "docx", "profile": "prepared_report_v1"},
        "handoff_output_instructions", "Give it instructions",
    ),
    (
        {"deliverable": "tracker", "output_format": "csv", "profile": "exact_tabular_records_v1",
         "instructions": "One row per project."},
        "handoff_output_instructions", "Remove its instructions",
    ),
    (
        {"deliverable": "tracker", "output_format": "csv", "profile": "exact_tabular_records_v1",
         "columns": ["project"]},
        "handoff_output_invalid", "takes no options",
    ),
    (
        {"deliverable": "sheet", "output_format": "xlsx", "profile": "assembled_document_v1"},
        "handoff_output_profile_unsupported", "tabular_workbook_v1",
    ),
    # A deck is written by its own task (from 1.0.212), so it needs instructions, and its
    # profile carries its own title, so it takes no options.
    (
        {"deliverable": "deck", "output_format": "pptx", "profile": "prepared_slide_deck_v1"},
        "handoff_output_instructions", "Give it instructions",
    ),
    (
        {"deliverable": "deck", "output_format": "pptx", "profile": "prepared_slide_deck_v1",
         "title": "Findings", "instructions": "Make a deck of the findings."},
        "handoff_output_invalid", "takes no options",
    ),
    (
        {"deliverable": "deck", "output_format": "pptx", "profile": "document_transform_v1",
         "instructions": "Update the deck."},
        "handoff_output_profile_unsupported", "prepared_slide_deck_v1",
    ),
])
def test_outputs_a_hand_off_cannot_make_are_refused_with_what_it_accepts(harness, output, code, words):
    result = _dry_run(harness, {**DOCS, "outputs": [output]}, DOC_HANDLES)
    assert result["ok"] is False
    assert _codes(result) == [code], result["errors"]
    assert words in result["errors"][0]["message"], result["errors"][0]["message"]


def test_outputs_that_need_more_tasks_than_allowed_are_refused(harness):
    harness.settings["workflow_max_tasks"] = 3
    result = _dry_run(harness, WITH_OUTPUTS, DOC_HANDLES)
    assert result["ok"] is False
    assert _codes(result) == ["handoff_output_limit"], result["errors"]
    assert "need 7 workflow tasks" in result["errors"][0]["message"]


def test_file_admissions_come_from_the_reserve(harness):
    builder = harness.draft_modules[BUILDER_MODULE]
    assert builder.HANDOFF_MAX_LOOP_ITEMS == 2000
    assert builder.HANDOFF_OUTPUT_ADMISSIONS == builder.HANDOFF_MAX_OUTPUTS * 2
    drafts = harness.drafts
    sources = [drafts.handoff_output_source(output) for output in OUTPUTS]
    assert sources == ["text", "records", "json"]
    assert builder.handoff_output_task_count(sources) == 5
    assert builder.handoff_output_task_count(["records"]) == 1


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
