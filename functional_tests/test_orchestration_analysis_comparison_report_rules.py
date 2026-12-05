#!/usr/bin/env python3
# test_orchestration_analysis_comparison_report_rules.py
"""
Functional test for the reports of document analysis and comparison and their Word and PDF rules.
Version: 1.0.13
Implemented in: 1.0.13

This test ensures that a report written by a document analysis or a document comparison (its
optional ``report`` output) is held to its Word or PDF file's rules by its file step, and why it
is not held to them when it is written, as compose content is from 1.0.9: neither producer has a
correction that can return a refusal to the report's author. An analysis report is assembled by
the server from the saved findings, with no model call, and the analysis's only correction (a
window reply's malformed fields) may not change a value. A comparison report is the text of one
model call, made once. So the report is not checked when it is written, it is kept, its file
step refuses it under the renderer's rule, the planner is given that rule with the step that
wrote the report, and the failed file step's log record names the capability that wrote the
content. Every run goes through the real harness, the real producers and the real renderers;
only source, model and storage I/O are doubled.
"""

import hashlib
import importlib
import json
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401
from test_orchestration_internal_analysis import findings_from_original_source  # noqa: E402
from test_orchestration_reason_render_pipeline import narrative_io  # noqa: E402,F401
from test_support.app_stubs import APP_ROOT  # noqa: E402
from test_support.orchestration_harness_execution import render_step  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

CHECKED = "[ORCHESTRATION_OUTPUT] Prepared content was checked against its file's rules."
STEP_FAILED = "did not produce its file"
REPORT = "prepared_report_v1"
SLICE = "<DocumentSlice>\n"
PAIRWISE = "You are comparing two documents"
# A value no PDF line can hold: one word wider than the page.
UNBROKEN = "X" * 600
# A value as text copied from a PDF page break holds it: a form feed no Word file can hold.
PAGE_BREAK = "Page one ends here.\fPage two starts here."
# A comparison written as a table with more columns than Word allows. (A comparison keeps its
# pairwise text as written, and a kept text has no space at its ends, so the table ends the text.)
WIDE_COMPARISON = (
    "# Comparison\n\nThe target changes every column.\n\n"
    "| " + " | ".join(f"c{index}" for index in range(70)) + " |\n"
    "|" + "---|" * 70 + "\n"
    "| " + " | ".join("1" for _ in range(70)) + " |"
)


def _hash(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _capture(monkeypatch):
    """Every log record of the composition, the executor and the late imports of the logger."""
    appinsights = importlib.import_module("functions_appinsights")
    events = []

    def record(message, **kwargs):
        events.append((message, kwargs.get("extra") or {}))

    for name in ("functions_orchestration_composition", "functions_orchestration_executor"):
        monkeypatch.setattr(importlib.import_module(name), "log_event", record)
    monkeypatch.setattr(appinsights, "log_event", record)
    return events


def _records(events, text):
    return [extra for message, extra in events if text in message]


def _logged(extra):
    """What the log keeps of one record's fields: the telemetry filter, applied for real."""
    return importlib.import_module("functions_appinsights")._build_logger_extra("message", extra)


def _steps(harness):
    return {row["step_id"]: row for row in harness.run_store.list_run_steps(harness.run_id, "owner", "conversation-1")}


def _prompt(harness):
    return harness.model_calls[-1]["messages"][-1]["content"]


def _analysis_reply(harness, value):
    """A window's findings from its original source, the first with ``value`` among its values."""
    def reply():
        found = json.loads(findings_from_original_source(_prompt(harness)))
        if found["findings"]:
            found["findings"][0]["values"]["reference"] = value
        return json.dumps(found)

    return reply


def _comparison_reply(harness, report):
    """Source summaries from their original source; every other call writes ``report``."""
    def reply():
        prompt = _prompt(harness)
        return findings_from_original_source(prompt) if SLICE in prompt else report

    return reply


def _check_on(harness):
    rendering = importlib.import_module("functions_orchestration_rendering")
    harness.settings[rendering.FILE_CONTENT_CHECK_SETTING] = True


def test_version_names_the_content_producer_of_a_failed_file_step():
    assert_app_version_at_least("1.0.13")


# ------------------------------------------------------------------------------------------
# End to end: the report is kept and refused by its file step under the renderer's rule
# ------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("output_format", "value", "rule", "measured"), [
    ("pdf", UNBROKEN, "text_not_laid_out", {"block_number": 4, "block_tag": "ul"}),
    ("docx", PAGE_BREAK, "character_a_file_cannot_hold", {"character_code": 12}),
])
def test_an_analysis_report_its_file_refuses_is_kept_and_refused_by_its_file_step(
    harness, narrative_io, monkeypatch, output_format, value, rule, measured,
):
    print(f"Testing an analysis report a {output_format} file refuses...")
    _check_on(harness)
    events = _capture(monkeypatch)
    harness.create(
        [
            {
                "step_id": "analyze", "capability_id": "document_analyze",
                "arguments": {
                    "document_ids": ["document-1"], "doc_scope": "personal",
                    "analysis_prompt": "Retain every original finding, including the last item.",
                },
                "outputs": [
                    {"name": "findings", "kind": "records-v1"},
                    {"name": "coverage", "kind": "structured-v1"},
                    {"name": "report", "kind": "markdown-v1"},
                ],
            },
            render_step("save", output_format, source="analyze", output="report", profile=REPORT),
        ],
        replies=[_analysis_reply(harness, value)] * 20,
        seeds={"document_ids": ["document-1"], "doc_scope": "personal"},
        original_seeds={"document_ids": ["document-1"], "doc_scope": "personal"},
    )
    execution = harness.prepare()
    execution.execute()

    # The analysis completed and its report is kept as the server assembled it from the
    # findings: every model call read a window of the source, and none was a correction.
    steps = _steps(harness)
    assert steps["analyze"]["status"] == "completed", steps["analyze"].get("failure")
    report = harness.services().results.open_result(
        execution.context.task_results["analyze"].output("report"),
    ).read_text()
    assert value in report and "Complete finding 006." in report
    assert harness.model_calls and all(SLICE in call["messages"][-1]["content"] for call in harness.model_calls)
    assert not any("<ResponseShapeCorrection>" in call["messages"][-1]["content"] for call in harness.model_calls)

    # No check when the report was written: its author cannot be given a refusal.
    assert _records(events, CHECKED) == []

    # The file step refuses it under the renderer's rule, and the same report is not
    # rendered again unchanged.
    failure = steps["save"]["failure"]
    assert steps["save"]["status"] == "failed" and failure["repeats_on_retry"] is True
    assert failure["render_refusal"]["rule"] == rule
    assert {name: failure["render_refusal"][name] for name in measured} == measured

    # The planner is given the rule with the step that wrote the report.
    successor = importlib.import_module("functions_orchestration_plan_successor")
    plan = harness.read()["plan"]
    assert successor.refused_content_producers(plan, "save") == ["analyze"]
    assert successor.refused_renders(plan, steps) == [("save", output_format, ["analyze"], rule)]

    # The failed file step's record names the capability that wrote its content.
    failed = _records(events, STEP_FAILED)
    assert len(failed) == 1
    record = failed[0]
    assert record["producer_capability_id"] == "document_analyze" and record["render_rule"] == rule
    assert record["output_format"] == output_format and record["step_id_hash"] == _hash("save")
    logged = _logged(record)
    assert logged["sc_producer_capability_id"] == "document_analyze" and logged["sc_render_rule"] == rule
    # Codes and counts only: none of the report's text is in the record.
    assert "XXXXXXXX" not in repr(record) and "Page one" not in repr(record)
    print("Test passed!")


def test_a_comparison_report_its_file_refuses_is_kept_and_refused_by_its_file_step(
    harness, narrative_io, monkeypatch,
):
    print("Testing a comparison report a Word file refuses...")
    _check_on(harness)
    events = _capture(monkeypatch)
    harness.create(
        [
            {
                "step_id": "compare", "capability_id": "document_compare",
                "arguments": {
                    "left_document_id": "document-1", "right_document_ids": ["target-1"],
                    "doc_scope": "personal", "comparison_prompt": "Compare all original source details.",
                },
                "outputs": [
                    {"name": "comparison", "kind": "comparison-v1"},
                    {"name": "coverage", "kind": "structured-v1"},
                    {"name": "report", "kind": "markdown-v1"},
                ],
            },
            render_step("save", "docx", source="compare", output="report", profile=REPORT),
        ],
        replies=[_comparison_reply(harness, WIDE_COMPARISON)] * 20,
        seeds={"document_ids": ["document-1", "target-1"], "doc_scope": "personal"},
        original_seeds={"document_ids": ["document-1", "target-1"], "doc_scope": "personal"},
    )
    execution = harness.prepare()
    execution.execute()

    # The comparison completed and its report is the text of its one comparison call.
    steps = _steps(harness)
    assert steps["compare"]["status"] == "completed", steps["compare"].get("failure")
    report = harness.services().results.open_result(
        execution.context.task_results["compare"].output("report"),
    ).read_text()
    assert report == WIDE_COMPARISON
    pairwise = [call for call in harness.model_calls if call["messages"][-1]["content"].startswith(PAIRWISE)]
    assert len(pairwise) == 1

    assert _records(events, CHECKED) == []
    failure = steps["save"]["failure"]
    assert steps["save"]["status"] == "failed" and failure["repeats_on_retry"] is True
    assert failure["render_refusal"]["rule"] == "table_has_more_columns_than_word_allows"
    assert failure["render_refusal"]["column_count"] == 70

    successor = importlib.import_module("functions_orchestration_plan_successor")
    plan = harness.read()["plan"]
    assert successor.refused_renders(plan, steps) == [
        ("save", "docx", ["compare"], "table_has_more_columns_than_word_allows"),
    ]

    failed = _records(events, STEP_FAILED)
    assert len(failed) == 1
    assert failed[0]["producer_capability_id"] == "document_compare"
    assert failed[0]["refusal_column_count"] == 70
    assert _logged(failed[0])["sc_producer_capability_id"] == "document_compare"
    assert "c69" not in repr(failed[0])
    print("Test passed!")


# ------------------------------------------------------------------------------------------
# Why the report cannot be corrected by its author
# ------------------------------------------------------------------------------------------

def _window_reply(value, caveats):
    return json.dumps({"findings": [{
        "finding_key": "item-001", "values": {"item": "001", "reference": value},
        "status": "supported", "issues": [], "caveats": caveats,
        "evidence": [{"chunk_sequence": 1, "quote": "Item 001 contains original source detail."}],
    }]})


def test_the_analysis_correction_may_not_change_a_value():
    """A report's rule would be carried by a changed value, which the correction refuses."""
    results = importlib.import_module("functions_document_analysis_results")
    original = _window_reply(UNBROKEN, "One caveat.")
    errors = results.analysis_response_shape_errors(original)
    assert errors == [{"finding_index": 0, "field": "caveats", "code": "invalid_caveats"}]

    # The correction it has: the malformed field's shape, every value as it was.
    results.validate_analysis_response_correction(original, _window_reply(UNBROKEN, ["One caveat."]), errors)
    # The same correction with the value a PDF line could hold is refused.
    with pytest.raises(ValueError, match="changed supported content"):
        results.validate_analysis_response_correction(original, _window_reply("X" * 60, ["One caveat."]), errors)
    # And a value is never a field the correction may rewrite.
    with pytest.raises(ValueError, match="cannot synthesize"):
        results.validate_analysis_response_correction(
            original, _window_reply("X" * 60, ["One caveat."]),
            [*errors, {"finding_index": 0, "field": "values", "code": "invalid_values"}],
        )


def test_the_analysis_report_is_assembled_from_the_findings_alone():
    """The same findings give the same report, with each value as its finding holds it."""
    results = importlib.import_module("functions_document_analysis_results")
    result = {
        "analysis_result_version": "analyze-final-v1",
        "authoritative_result": {"kind": "records", "value": [{
            "document_id": "document-1", "values": {"item": "001", "reference": UNBROKEN},
            "source": {"file_name": "document-1.pdf"}, "evidence_refs": [],
        }]},
        "analysis_validation": {"status": "valid", "coverage": {}, "limitations": ["One limitation."]},
    }
    report = results.build_document_analysis_report(result)
    assert report == results.build_document_analysis_report(json.loads(json.dumps(result)))
    assert UNBROKEN in report


# ------------------------------------------------------------------------------------------
# The record of a failed file step
# ------------------------------------------------------------------------------------------

def test_a_failed_file_step_names_the_capability_that_wrote_its_content():
    executor = importlib.import_module("functions_orchestration_executor")
    context = SimpleNamespace(plan_steps=[
        {"step_id": "prepare", "capability_id": "compose"},
        {"step_id": "analyze", "capability_id": "document_analyze"},
        {"step_id": "compare", "capability_id": "document_compare"},
    ])
    for source, capability in (
        ("prepare", "compose"), ("analyze", "document_analyze"), ("compare", "document_compare"),
    ):
        step = render_step("save", "pdf", source=source, output="report", profile=REPORT)
        assert executor._content_producer_capability(context, step) == capability
    # A step the plan does not hold, no plan, or no source binding: nothing is named.
    assert executor._content_producer_capability(
        context, render_step("save", "pdf", source="elsewhere", output="report", profile=REPORT),
    ) is None
    assert executor._content_producer_capability(
        SimpleNamespace(), render_step("save", "pdf", source="prepare", profile=REPORT),
    ) is None
    assert executor._content_producer_capability(context, {"step_id": "save", "inputs": None}) is None
    assert executor._content_producer_capability(
        context, {"step_id": "save", "inputs": {"source": {"binding": None}}},
    ) is None
    # The field reaches the log as its value.
    logged = _logged({"producer_capability_id": "document_compare"})
    assert logged["sc_producer_capability_id"] == "document_compare"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
