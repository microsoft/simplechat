#!/usr/bin/env python3
# test_orchestration_chart_without_values.py
"""
Functional test for a chart that holds no values.
Version: 1.0.189
Implemented in: 0.261.552

This test ensures that a chart block whose datasets hold no number is found by its shape;
that its author is told once, with the chart's own title, labels and counts; that a chart
given its numbers after that is kept and delivered; and that a chart which still has none
is left out of the reply and reported as not delivered for that reason.
"""

import importlib
import json
import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from test_orchestration_compose_output_retry import (  # noqa: E402
    _compose_calls, _store_visual, _visual_answers,
)
from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401
from test_support.orchestration_harness_execution import input_binding  # noqa: E402

deliverables = importlib.import_module("functions_orchestration_deliverables")
charts = importlib.import_module("functions_chart_operations")


def _chart(values, *, title="U.S. Federal Budget Deficit, FY 2022-FY 2026", label="Annual deficit ($)"):
    return charts.build_inline_chart_markdown({
        "version": 1, "kind": "chart", "chartType": "bar", "title": title,
        "data": {
            "labels": [f"FY {2022 + index}" for index in range(len(values))],
            "datasets": [{"label": label, "data": values}],
        },
        "summary": "No annual deficit values are available in the supplied research.",
    })


EMPTY = _chart([None, None, None, None, None])
DRAWN = _chart([1.38, 1.70, 1.83, 1.78, None])
PROSE = "The supplied research gives no annual deficit figures for these fiscal years."


def test_a_chart_with_no_number_is_found_by_its_shape():
    assert deliverables.charts_without_values(f"Before.\n\n{EMPTY}\n\nAfter.") == [{
        "title": "U.S. Federal Budget Deficit, FY 2022-FY 2026", "labels": 5,
        "datasets": [{"label": "Annual deficit ($)", "values": 5, "numbers": 0}],
    }]
    # One number is enough: a chart with a gap in it is still a chart.
    assert deliverables.charts_without_values(DRAWN) == []
    # Points, and values nested in a list, count as numbers. Text and booleans do not.
    points = charts.build_inline_chart_markdown({
        "chartType": "scatter", "data": {"datasets": [{"label": "Runs", "data": [{"x": 1, "y": 2.5}]}]},
    })
    assert deliverables.charts_without_values(points) == []
    texts = charts.build_inline_chart_markdown({
        "chartType": "bar", "data": {"labels": ["a", "b"], "datasets": [
            {"label": "First", "data": ["n/a", True]}, {"label": "Second", "data": []},
        ]},
    })
    assert deliverables.charts_without_values(texts) == [{
        "title": None, "labels": 2, "datasets": [
            {"label": "First", "values": 2, "numbers": 0}, {"label": "Second", "values": 0, "numbers": 0},
        ],
    }]
    # A block that is not a chart with a list of datasets is not judged, and neither is broken JSON.
    assert deliverables.charts_without_values('```simplechart\n{"chartType": "bar", "series": []}\n```') == []
    assert deliverables.charts_without_values('```simplechart\n{not json\n```') == []
    assert deliverables.charts_without_values(None) == []


def test_a_chart_with_no_number_is_left_out_and_nothing_else_is():
    text, removed = deliverables.strip_charts_without_values(f"{PROSE}\n\n{EMPTY}\n\nSource: Treasury.\n")
    assert removed == 1 and "simplechart" not in text
    assert text == f"{PROSE}\n\nSource: Treasury.\n"
    both = f"{PROSE}\n\n{DRAWN}\n\n{EMPTY}"
    text, removed = deliverables.strip_charts_without_values(both)
    assert removed == 1 and text.count("```simplechart") == 1 and "1.38" in text
    assert deliverables.strip_charts_without_values(DRAWN) == (DRAWN, 0)
    # A reply that is only an empty chart is left as it is: there would be nothing to deliver.
    assert deliverables.strip_charts_without_values(EMPTY) == (EMPTY, 0)


def test_the_author_is_told_the_chart_it_wrote_and_nothing_about_any_other_case():
    composition = importlib.import_module("functions_orchestration_composition")
    finding = composition._chart_values_finding({"answer": f"{PROSE}\n\n{EMPTY}", "rows": [{"a": 1}]})
    assert finding.startswith("A chart in your reply holds no values: {")
    told, _end = json.JSONDecoder().raw_decode(finding[finding.index("{"):])
    assert told == {"charts_without_values": [{
        "title": "U.S. Federal Budget Deficit, FY 2022-FY 2026", "labels": 5,
        "datasets": [{"label": "Annual deficit ($)", "values": 5, "numbers": 0}],
    }]}
    assert "leave the chart out and say in the reply which values" in finding
    assert composition._chart_values_finding({"answer": DRAWN}) == ""
    assert composition._chart_values_finding({"answer": PROSE}) == ""


def test_a_chart_missing_for_want_of_values_is_reported_as_that():
    plan = {
        "deliverables": [{
            "id": "chart", "kind": "chart", "requested": "explicit", "status": "planned",
            "description": "A simple chart of the deficit.",
        }],
        "steps": [{
            "step_id": "answer", "capability_id": "compose", "enabled": True, "delivers": ["chart"],
            "outputs": [{"name": "answer", "kind": "markdown-v1"}], "inputs": {}, "arguments": {},
        }],
        "final_response": input_binding("answer"),
    }
    statuses = {"answer": "completed"}
    states, redraw = deliverables.visual_delivery(plan, statuses, PROSE, {}, without_values={"answer"})
    assert states == [{
        "id": "chart", "state": "not_delivered", "reason": "chart_without_values",
        "message": "The results held no values to chart.",
    }]
    # The answer step was told in place; it is not run again for the chart (from 1.0.189).
    assert redraw == []
    states, _redraw = deliverables.visual_delivery(plan, statuses, PROSE, {})
    assert states[0]["message"] == "The answer did not include it."
    states, redraw = deliverables.visual_delivery(plan, statuses, DRAWN, {}, without_values={"answer"})
    assert states == [{"id": "chart", "state": "delivered"}] and redraw == []


def test_a_chart_with_no_values_is_told_once_and_then_not_drawn(harness):
    """The whole path: the empty chart, the finding, the reply without it, and what is reported."""
    _store_visual(harness, [f"{PROSE}\n\n{EMPTY}", f"{PROSE}\n\n{EMPTY}"], kind="chart")

    harness.prepare().execute()

    saved = harness.read()
    (answer,) = _visual_answers(harness)
    calls = _compose_calls(harness)
    # One corrective call, told the chart's own facts.
    assert len(calls) == 2
    correction = calls[1]["messages"][-1]["content"]
    assert correction.startswith("A chart in your reply holds no values: {")
    assert '"numbers": 0' in correction and '"values": 5' in correction
    assert "Annual deficit ($)" in correction
    # The empty chart is not drawn, the prose stands, and the chart is reported for what it is.
    assert "simplechart" not in answer["content"] and PROSE in answer["content"]
    assert saved["deliverable_states"] == [{
        "id": "visual", "state": "not_delivered", "message": "The results held no values to chart.",
    }]
    assert "The results held no values to chart." in answer["content"]
    # The answer step answered for the chart; the answer is delivered with the note and nothing
    # runs again (from 1.0.189). Before, the attempt failed and the same plan ran again.
    assert saved["outcome"] == "completed" and saved.get("failure") is None
    assert saved["redraw_step_ids"] == []


def test_a_chart_given_its_numbers_after_the_finding_is_delivered(harness):
    _store_visual(harness, [f"{PROSE}\n\n{EMPTY}", f"The deficits are charted below.\n\n{DRAWN}"], kind="chart")

    harness.prepare().execute()

    saved = harness.read()
    (answer,) = _visual_answers(harness)
    assert len(_compose_calls(harness)) == 2
    assert saved["status"] == saved["outcome"] == "completed"
    assert saved["deliverable_states"] == [{"id": "visual", "state": "delivered"}]
    assert answer["content"].count("```simplechart") == 1 and "Not delivered" not in answer["content"]


def test_a_chart_that_has_numbers_gets_no_correction(harness):
    _store_visual(harness, [f"The deficits are charted below.\n\n{DRAWN}"], kind="chart")

    harness.prepare().execute()

    assert len(_compose_calls(harness)) == 1
    assert harness.read()["deliverable_states"] == [{"id": "visual", "state": "delivered"}]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
