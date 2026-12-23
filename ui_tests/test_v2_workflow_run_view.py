# test_v2_workflow_run_view.py
"""
UI tests for a workflow run drawn step by step.
Version: 1.0.296
Implemented in: 1.0.296

A workflow's Runs tab draws the latest run on the workflow that ran, with what each step did on
its box and the same steps told in order beside it. Picking an earlier run draws that one. Each
step's technical details open under it, and the run's full record stays one click away. The task
builder's Last run switch shows the same view beside the canvas. These tests drive the real V2
SPA bundle against the closed workflow API fixture; the run's step summary is the fixture's.
Build the V2 application first (npm run build in application/v2_ui).
"""

import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "ui_tests"))
sys.path.insert(0, str(ROOT / "ui_tests" / "fixtures"))

from ui_tests.fixtures.workflow_editor import (  # noqa: E402
    WORKFLOW_ID,
    connect_options,
    workflow_ui,
)

from ui_tests.fixtures.workflow_workbench import open_workflow_runs, workflow_editor, workflow_editor_path  # noqa: E402

# pytest finds these fixtures by name in this module.
__all__ = ["connect_options", "workflow_ui"]

QUARTERLY = "Quarterly review workflow"
LATEST, EARLIER = "run-latest", "run-earlier"
RUNS = [
    {"id": LATEST, "workflow_id": WORKFLOW_ID, "status": "failed", "trigger_source": "manual", "definition_version": 2,
     "started_at": "2026-12-18T06:00:00Z", "completed_at": "2026-12-18T06:01:10Z"},
    {"id": EARLIER, "workflow_id": WORKFLOW_ID, "status": "completed", "trigger_source": "manual", "definition_version": 2,
     "started_at": "2026-12-17T06:00:00Z", "completed_at": "2026-12-17T06:02:00Z"},
]


def row(step_id, **fields):
    return {
        "id": step_id, "state": "done", "total": 1, "done": 1, "failed": 0, "skipped": 0, "running": 0, "waiting": 0,
        "points_to_confirm": 0, "yes": 0, "no": 0, "skipped_ahead": 0, "skip_reason": None,
        "started_at": "2026-12-18T06:00:00Z", "completed_at": "2026-12-18T06:00:40Z", "error": None, "executions": [],
        **fields,
    }


def steps(run, rows, *, changed=False):
    return {
        "workflow_id": WORKFLOW_ID, "run_id": run["id"], "structured": False, "partial": False, "changed_since": changed,
        "run": {name: run.get(name) for name in ("id", "status", "started_at", "completed_at", "trigger_source")},
        "definition": {"definition_version": 2, "tasks": [
            {"id": "task-a", "type": "instructions", "name": "Collect evidence", "order": 1},
            {"id": "task-b", "type": "instructions", "name": "Summarize evidence", "order": 2},
        ]},
        "steps": rows, "runtime": None,
    }


@pytest.fixture
def runs_ui(workflow_ui):
    ui = workflow_ui
    ui.workflow_runs[WORKFLOW_ID] = RUNS
    ui.run_steps = {
        LATEST: steps(RUNS[0], [
            row("task-a", workflow_result=None, points_to_confirm=1),
            row("task-b", state="failed", done=0, failed=1, error={"message": "The model could not be reached."}),
        ]),
        EARLIER: steps(RUNS[1], [row("task-a"), row("task-b")], changed=True),
    }
    return ui


def step_reads(ui, run_id):
    return [entry for entry in ui.requests if entry.path == f"/api/user/workflows/{WORKFLOW_ID}/runs/{run_id}/steps"]


@pytest.mark.ui
def test_the_latest_run_is_drawn_step_by_step_and_an_earlier_one_on_request(runs_ui):
    ui, page = runs_ui, runs_ui.page
    ui.open("/workspace/workflows", width=1440, height=1000)
    runs = open_workflow_runs(page, QUARTERLY)
    view = runs.get_by_role("region", name="Run, step by step", exact=True)
    expect(view).to_be_visible()
    expect(view.get_by_role("heading", name='Stopped at "Summarize evidence"', exact=True)).to_be_visible()
    account = view.get_by_role("list", name="Steps of this run", exact=True)
    expect(account.locator(":scope > li")).to_have_count(2)
    expect(account.locator("[data-run-step='task-a']")).to_contain_text("Delivered with points to confirm")
    expect(account.locator("[data-run-step='task-b']")).to_contain_text("Stopped here")
    expect(account.locator("[data-run-step='task-b']")).to_contain_text("The model could not be reached.")
    # The boxes say the same, on the workflow drawn as it ran.
    drawing = view.locator("[data-workflow-run-drawing]")
    expect(drawing.locator(".react-flow__node[data-id='task-a']")).to_contain_text("Delivered with points to confirm")
    expect(drawing.locator(".react-flow__node[data-id='task-b']")).to_contain_text("Stopped here")
    expect(drawing.locator(".react-flow__node[data-id='builder:finish']")).to_contain_text("Not reached")
    # Clicking a box finds its step in the account.
    drawing.locator(".react-flow__node[data-id='task-b']").click()
    expect(account.get_by_role("button", name="Summarize evidence", exact=True)).to_have_attribute("aria-pressed", "true")
    assert len(step_reads(ui, LATEST)) == 1
    assert not step_reads(ui, EARLIER)
    assert not [entry for entry in ui.requests if entry.path.endswith("/items")]

    history = runs.get_by_role("list", name="Workflow run history", exact=True)
    history.locator(":scope > li").nth(1).get_by_role("button").first.click()
    expect(view.get_by_role("heading", name="Finished", exact=True)).to_be_visible()
    expect(view.get_by_text("The workflow has changed since this run. It is drawn as it was when it ran.", exact=True)).to_be_visible()
    expect(history.locator('button[aria-pressed="true"]')).to_have_count(1)
    assert len(step_reads(ui, EARLIER)) == 1
    assert not ui.non_navigation_writes
    ui.assert_no_overflow()


@pytest.mark.ui
def test_a_steps_technical_details_and_the_runs_full_record_open_under_it(runs_ui):
    ui, page = runs_ui, runs_ui.page
    ui.open("/workspace/workflows", width=1440, height=1000)
    runs = open_workflow_runs(page, QUARTERLY)
    account = runs.get_by_role("list", name="Steps of this run", exact=True)
    step = account.locator("[data-run-step='task-a']")
    details = step.get_by_role("button", name="Technical details", exact=True)
    expect(details).to_have_attribute("aria-expanded", "false")
    details.click()
    expect(details).to_have_attribute("aria-expanded", "true")
    # A plain run's step shows its task item: only this task's, not the others'.
    expect(step.get_by_text("Collect evidence").first).to_be_visible()
    expect(step.get_by_text("Skipped document attachment")).to_have_count(0)

    whole = runs.get_by_role("button", name="Technical details for this run", exact=True)
    whole.click()
    expect(runs.get_by_role("button", name="Hide technical details for this run", exact=True)).to_be_visible()
    expect(runs.get_by_role("list", name="Workflow run task results", exact=True)).to_be_visible()
    assert not ui.non_navigation_writes


@pytest.mark.ui
def test_a_run_the_server_no_longer_shows_says_so(runs_ui):
    ui, page = runs_ui, runs_ui.page
    ui.reject_next("GET", f"/api/user/workflows/{WORKFLOW_ID}/runs/{LATEST}/steps", status=404, error="Workflow run not found.")
    ui.open("/workspace/workflows", width=1440, height=1000)
    runs = open_workflow_runs(page, QUARTERLY)
    expect(runs.get_by_role("alert").filter(has_text="This workflow run is no longer available.")).to_be_visible()


@pytest.mark.ui
def test_the_task_builder_shows_the_latest_run_beside_editing(runs_ui):
    ui, page = runs_ui, runs_ui.page
    page.set_viewport_size({"width": 1600, "height": 1000})
    ui.open(workflow_editor_path(WORKFLOW_ID))
    editor = workflow_editor(page)
    expect(editor).to_be_visible()
    editor.get_by_role("button", name="Open task builder", exact=True).click()
    builder = page.get_by_role("dialog", name="Task builder", exact=True)
    expect(builder).to_be_visible()
    switch = builder.get_by_role("radiogroup", name="Show", exact=True)
    expect(switch).to_be_visible()
    expect(switch.get_by_role("radio", name="Edit", exact=True)).to_be_checked()
    switch.get_by_role("radio", name="Last run", exact=True).click()
    view = builder.get_by_role("region", name="Run, step by step", exact=True)
    expect(view).to_be_visible()
    expect(view.get_by_role("heading", name='Stopped at "Summarize evidence"', exact=True)).to_be_visible()
    # Editing tools step aside while the run is shown.
    expect(builder.get_by_role("button", name="Ask AI", exact=True)).to_have_count(0)
    # Escape goes back to editing first, then a second Escape leaves the builder.
    page.keyboard.press("Escape")
    expect(view).to_have_count(0)
    expect(switch.get_by_role("radio", name="Edit", exact=True)).to_be_checked()
    expect(builder.locator(".react-flow__node[data-id='task-a']")).to_be_visible()
    assert len(step_reads(ui, LATEST)) == 1
    assert not ui.non_navigation_writes


@pytest.mark.ui
def test_a_workflow_that_has_not_run_has_no_last_run_switch(workflow_ui):
    ui, page = workflow_ui, workflow_ui.page
    ui.workflow_runs[WORKFLOW_ID] = []
    page.set_viewport_size({"width": 1600, "height": 1000})
    ui.open(workflow_editor_path(WORKFLOW_ID))
    editor = workflow_editor(page)
    editor.get_by_role("button", name="Open task builder", exact=True).click()
    builder = page.get_by_role("dialog", name="Task builder", exact=True)
    expect(builder.locator(".react-flow__node").first).to_be_visible()
    page.wait_for_timeout(300)
    expect(builder.get_by_role("radiogroup", name="Show", exact=True)).to_have_count(0)
