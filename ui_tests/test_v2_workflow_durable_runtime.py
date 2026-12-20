# test_v2_workflow_durable_runtime.py
"""
UI tests for native V2 durable workflow runtime controls.
Version: 1.0.296
Implemented in: 0.261.111
Workflow status freshness and readable run labels: 0.261.362
The Workflows workbench and the routed editor page replace the list rows and the editor dialog: 0.261.271
All new and durable workflows are durable without a toggle, with legacy upgrade in Execution: 0.261.381
Updated for the current workflow editor: a task's approval is set in its task builder settings (1.0.284): 1.0.309

These tests use the real V2 SPA bundle with a closed API fixture. They cover
durable authoring defaults, pre-task approval payloads, queued run responses,
runtime gates, stale decisions, recovery confirmation, read-only runtime views,
cancel/resume controls, and polling cleanup.
"""

import re
import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "ui_tests"))
sys.path.insert(0, str(ROOT / "ui_tests" / "fixtures"))

from ui_tests.fixtures.workflow_editor import (  # noqa: E402
    DURABLE_WORKFLOW_ID,
    WORKFLOW_ID,
    connect_options,  # noqa: F401
    workflow_ui,  # noqa: F401
)
from ui_tests.fixtures import workflow_task_builder as steps  # noqa: E402
from ui_tests.fixtures.workflow_workbench import (  # noqa: E402
    create_workflow,
    edit_workflow,
    leave_workflow_runs,
    open_workflow_runs,
    select_workflow,
    workflow_editor,
)


pytestmark = pytest.mark.ui


def labelled(page, name):
    return page.get_by_label(re.compile(rf"^{re.escape(name)}(?:\s*\*)?\s*$"))


def durable_toggle(page):
    return page.get_by_label(re.compile(r"^Durable execution"))


def approval_toggle(page):
    return page.get_by_label(re.compile(r"^Require approval before this task"))


def workflow_post(ui):
    writes = [
        request for request in ui.workflow_writes
        if request.method == "POST" and request.path in {"/api/user/workflows", "/api/group/workflows"}
    ]
    assert writes, "Expected a workflow save request."
    return writes[-1]


def runtime_decisions(ui):
    return [
        request for request in ui.writes
        if request.path.endswith("/runtime/decision")
    ]


def expand_durable_history(page):
    runs = open_workflow_runs(page, "Durable approval workflow")
    runs.get_by_role("button", name="Technical details for this run", exact=True).click()
    expect(runs.get_by_text("Run memory", exact=True)).to_be_visible()
    runs.get_by_text("Run memory", exact=True).click()
    expect(runs.get_by_text("Checkpoint units and attempts", exact=True)).to_be_visible()
    return runs


@pytest.mark.parametrize("reason", ["not_committed", "candidate_unverified"])
def test_failed_task_history_shows_safe_error_without_loading_an_absent_excerpt(workflow_ui, reason):
    ui, page = workflow_ui, workflow_ui.page
    failure = '<img src=x onerror="window.workflowXss=true"> The selected model request failed.'
    page.route(f"**/api/user/workflows/{WORKFLOW_ID}/runs/run-1/items", lambda route: route.fulfill(json={
        "workflow_id": WORKFLOW_ID, "run_id": "run-1", "items": [{
            "id": "failed-task", "item_type": "task", "task_id": "task-a", "label": "Failed request",
            "status": "incomplete" if reason == "candidate_unverified" else "failed",
            "error": failure, "error_code": "model_endpoint_configuration_invalid",
            "request_stage": "capability_validation", "missing_capability": "toolCalling",
            "failure_phase": "request", "effect_certainty": "none", "correlation_reference": "abc12345",
            "workflow_result": {}, "result_availability": {"available": False, "reason": reason},
        }],
    }))
    ui.open("/workspace/workflows")
    runs = open_workflow_runs(page, "Quarterly review workflow")
    runs.get_by_role("button", name="Technical details for this run", exact=True).click()
    details = runs.get_by_label("Failure details")
    expect(details).to_contain_text(failure)
    expect(details).to_contain_text("model_endpoint_configuration_invalid")
    expect(details).to_contain_text("toolCalling")
    expect(runs.get_by_role("button", name="Load result excerpt", exact=True)).to_have_count(0)
    if reason == "candidate_unverified":
        expect(runs.get_by_text("A generated candidate is unverified. No result artifact was committed.", exact=True)).to_be_visible()
    assert not any(request.path.endswith("/result") for request in ui.requests)
    assert page.locator("img[src=x]").count() == 0
    assert page.evaluate("() => window.workflowXss === true") is False


def test_durable_default_existing_preservation_and_task_approval_payload(workflow_ui):
    ui, page = workflow_ui, workflow_ui.page
    ui.open("/workspace/workflows")

    create_workflow(page)
    expect(workflow_editor(page, "Create workflow")).to_be_visible()
    expect(durable_toggle(page)).to_have_count(0)
    labelled(page, "Workflow name").fill("Durable default workflow")
    labelled(page, "Model").select_option(label="Workspace GPT · aoai")
    labelled(page, "Instructions").first.fill("Run durably by default.")
    page.get_by_role("button", name="Save workflow", exact=True).click()

    body = workflow_post(ui).body
    assert body["durable_execution"] is True
    assert "approval" not in body["tasks"][0]

    edit_workflow(page, "Durable approval workflow")
    expect(durable_toggle(page)).to_have_count(0)
    page.get_by_role("button", name="Cancel", exact=True).click()

    edit_workflow(page, "Quarterly review workflow")
    expect(durable_toggle(page)).not_to_be_checked()
    labelled(page, "Description").first.fill("Legacy workflow stays non-durable unless opted in.")
    page.get_by_role("button", name="Save workflow", exact=True).click()
    legacy_body = workflow_post(ui).body
    assert legacy_body["id"] == WORKFLOW_ID
    assert "durable_execution" not in legacy_body

    edit_workflow(page, "Quarterly review workflow")
    expect(durable_toggle(page)).not_to_be_checked()
    # A task's approval is in its settings in the task builder (1.0.284); durable execution stays
    # on the workflow page.
    task = steps.step(page, "Collect evidence").open()
    approval_toggle(task).first.check(force=True)
    labelled(task, "Approval message for Collect evidence").fill("Human approval required before this task.")
    steps.close_builder(page)
    expect(durable_toggle(page)).to_be_checked()
    page.get_by_role("button", name="Save workflow", exact=True).click()

    approval_body = workflow_post(ui).body
    assert approval_body["id"] == WORKFLOW_ID
    assert approval_body["durable_execution"] is True
    assert approval_body["tasks"][0]["approval"] == {
        "required": True,
        "message": "Human approval required before this task.",
    }

    edit_workflow(page, "Quarterly review workflow")
    expect(durable_toggle(page)).to_have_count(0)


def test_queued_run_response_expands_live_runtime_without_blocking(workflow_ui):
    ui, page = workflow_ui, workflow_ui.page
    ui.open("/workspace/workflows")

    detail = select_workflow(page, "Durable approval workflow")
    detail.get_by_role("button", name="Run Durable approval workflow", exact=True).click()
    expect(detail.locator("header").get_by_text("Queued", exact=True)).to_be_visible()
    page.get_by_role("button", name="Technical details for this run", exact=True).first.click()
    expect(page.get_by_text("Version 1", exact=True)).to_be_visible()

    run_posts = [
        request for request in ui.writes
        if request.method == "POST" and request.path == f"/api/user/workflows/{DURABLE_WORKFLOW_ID}/run"
    ]
    assert len(run_posts) == 1


def test_waiting_approval_reload_retry_request_id_and_stale_gate_refresh(workflow_ui):
    ui, page = workflow_ui, workflow_ui.page
    ui.open("/workspace/workflows")
    expand_durable_history(page)

    expect(page.get_by_text("Approval is required before Approval task starts.", exact=True)).to_be_visible()
    ui.fail_next_runtime_decision(503)
    page.get_by_role("button", name="Approve task", exact=True).click()
    expect(page.get_by_role("alert").filter(has_text="Retry uses the same request id")).to_be_visible()
    page.get_by_role("button", name="Approve task", exact=True).click()
    expect(page.get_by_text("queued", exact=True).first).to_be_visible()
    decision_writes = runtime_decisions(ui)
    assert len(decision_writes) == 2
    assert decision_writes[0].body["choice"] == "approve"
    assert decision_writes[0].body["request_id"] == decision_writes[1].body["request_id"]

    runtime = ui.runtime_projection(
        state="waiting_approval",
        version=5,
        gate={
            "id": "approval-gate-stale",
            "kind": "approval",
            "unit_id": "approval-task",
            "input_digest": "sha256:stale",
            "reason": "Approval is required before a stale test.",
            "choices": ["approve", "reject"],
        },
    )
    ui.set_runtime(DURABLE_WORKFLOW_ID, "durable-run-1", runtime)
    page.reload()
    expand_durable_history(page)
    before = len(runtime_decisions(ui))
    ui.stale_next_runtime_decision()
    page.get_by_role("button", name="Approve task", exact=True).click()
    expect(page.get_by_role("alert").filter(has_text="Runtime changed before your decision")).to_be_visible()
    expect(page.get_by_text("Approval is still required for the refreshed gate.", exact=True)).to_be_visible()
    assert len(runtime_decisions(ui)) == before + 1

    forbidden_runtime = ui.runtime_projection(
        state="waiting_approval",
        version=13,
        gate={
            "id": "approval-gate-forbidden",
            "kind": "approval",
            "unit_id": "approval-task",
            "input_digest": "sha256:forbidden",
            "reason": "Approval is required before a permission test.",
            "choices": ["approve", "reject"],
        },
    )
    ui.set_runtime(DURABLE_WORKFLOW_ID, "durable-run-1", forbidden_runtime)
    page.reload()
    expand_durable_history(page)
    ui.fail_next_runtime_decision(403)
    page.get_by_role("button", name="Approve task", exact=True).click()
    expect(page.get_by_role("alert").filter(has_text="no longer have access")).to_be_visible()
    expect(page.get_by_role("button", name="Approve task", exact=True)).to_have_count(0)


def test_output_recovery_and_readonly_gates_show_correct_controls(workflow_ui):
    ui, page = workflow_ui, workflow_ui.page
    output_runtime = ui.runtime_projection(
        state="waiting_output",
        version=8,
        gate={
            "id": "output-gate",
            "kind": "output",
            "unit_id": "approval-task",
            "input_digest": "sha256:output",
            "reason": "The task has not produced the required output yet.",
            "choices": ["approve", "retry"],
        },
    )
    ui.set_runtime(DURABLE_WORKFLOW_ID, "output-run", output_runtime)
    ui.open("/workspace/workflows")
    expand_durable_history(page)
    expect(page.get_by_text("Waiting for required output.", exact=False)).to_be_visible()
    expect(page.get_by_role("button", name="Approve task", exact=True)).to_have_count(0)
    expect(page.get_by_role("button", name="Retry task", exact=True)).to_have_count(0)

    recovery_runtime = ui.runtime_projection(
        state="waiting_recovery",
        version=3,
        gate={
            "id": "recovery-gate",
            "kind": "recovery",
            "unit_id": "approval-task",
            "input_digest": "sha256:recovery",
            "reason": "The task failed and can be retried.",
            "choices": ["retry", "cancel"],
        },
    )
    ui.set_runtime(DURABLE_WORKFLOW_ID, "recovery-run", recovery_runtime)
    page.reload()
    expand_durable_history(page)
    page.get_by_role("button", name="Retry task", exact=True).click()
    expect(page.get_by_role("dialog", name="Retry task?", exact=True)).to_be_visible()
    assert not runtime_decisions(ui)
    page.get_by_role("dialog", name="Retry task?", exact=True).get_by_role("button", name="Retry task", exact=True).click()
    expect(page.get_by_text("queued", exact=True).first).to_be_visible()
    assert runtime_decisions(ui)[-1].body["choice"] == "retry"

    readonly_runtime = ui.runtime_projection(
        state="waiting_approval",
        version=4,
        gate={
            "id": "readonly-gate",
            "kind": "approval",
            "unit_id": "approval-task",
            "input_digest": "sha256:readonly",
            "reason": "Another approver owns this gate.",
            "choices": ["approve", "reject"],
        },
    )
    ui.set_runtime(DURABLE_WORKFLOW_ID, "readonly-run", readonly_runtime, can_decide=False)
    page.reload()
    expand_durable_history(page)
    expect(page.get_by_text("you do not have permission to approve", exact=False)).to_be_visible()
    expect(page.get_by_role("button", name="Approve task", exact=True)).to_have_count(0)
    expect(page.get_by_role("button", name="Reject task", exact=True)).to_have_count(0)

    pause_runtime = ui.runtime_projection(
        state="paused",
        version=7,
        gate={
            "id": "pause-cancel-gate",
            "kind": "pause",
            "unit_id": "file_sync",
            "input_digest": "sha256:changed-input",
            "reason": "The source changed since this checkpoint.",
            "choices": ["cancel"],
        },
    )
    ui.set_runtime(DURABLE_WORKFLOW_ID, "pause-run", pause_runtime)
    page.reload()
    expand_durable_history(page)
    expect(page.get_by_text("The source changed since this checkpoint.", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="Resume run", exact=True)).to_have_count(0)
    page.get_by_role("button", name="Cancel run", exact=True).click()
    expect(page.get_by_text("cancelled", exact=True).first).to_be_visible()
    assert runtime_decisions(ui)[-1].body["choice"] == "cancel"


def test_cancel_resume_controls_and_polling_cleanup(workflow_ui):
    ui, page = workflow_ui, workflow_ui.page
    running_runtime = ui.runtime_projection(state="running", version=6)
    ui.set_runtime(DURABLE_WORKFLOW_ID, "running-run", running_runtime)
    ui.open("/workspace/workflows")
    expand_durable_history(page)

    page.get_by_role("button", name="Cancel run", exact=True).click()
    expect(page.get_by_text("cancelled", exact=True).first).to_be_visible()
    cancel_writes = [
        request for request in ui.writes
        if request.method == "POST" and request.path == f"/api/user/workflows/{DURABLE_WORKFLOW_ID}/cancel"
    ]
    assert cancel_writes

    failed_runtime = ui.runtime_projection(state="failed", version=9, can_resume=True)
    ui.set_runtime(DURABLE_WORKFLOW_ID, "failed-run", failed_runtime)
    page.reload()
    expand_durable_history(page)
    ui.stale_next_runtime_resume()
    page.get_by_role("button", name="Resume run", exact=True).click()
    expect(page.get_by_role("alert").filter(has_text="Runtime changed before your resume request")).to_be_visible()
    expect(page.get_by_text("Review the refreshed checkpoint before resuming.", exact=True)).to_be_visible()
    first_resume_writes = [
        request for request in ui.writes
        if request.method == "POST" and request.path.endswith("/runtime/resume")
    ]
    assert first_resume_writes[-1].body["expected_version"] == 9
    page.get_by_role("button", name="Resume run", exact=True).click()
    expect(page.get_by_text("queued", exact=True).first).to_be_visible()
    resume_writes = [
        request for request in ui.writes
        if request.method == "POST" and request.path.endswith("/runtime/resume")
    ]
    assert resume_writes[-1].body["expected_version"] == 10
    assert resume_writes[-1].body["request_id"] != first_resume_writes[-1].body["request_id"]

    forbidden_resume = ui.runtime_projection(state="failed", version=12, can_resume=True)
    ui.set_runtime(DURABLE_WORKFLOW_ID, "forbidden-resume-run", forbidden_resume)
    page.reload()
    expand_durable_history(page)
    ui.fail_next_runtime_resume(403)
    page.get_by_role("button", name="Resume run", exact=True).click()
    expect(page.get_by_role("alert").filter(has_text="no longer have access")).to_be_visible()
    expect(page.get_by_role("button", name="Resume run", exact=True)).to_have_count(0)

    polling_runtime = ui.runtime_projection(state="running", version=11)
    polling_gate = ui.runtime_projection(
        state="waiting_approval",
        version=11,
        gate={
            "id": "heartbeat-gate",
            "kind": "approval",
            "unit_id": "task:extract",
            "input_digest": "sha256:heartbeat",
            "reason": "Heartbeat polling reached a new approval gate.",
            "choices": ["approve", "reject"],
        },
    )
    ui.set_runtime(DURABLE_WORKFLOW_ID, "polling-run", polling_runtime)
    ui.transition_runtime_on_get(DURABLE_WORKFLOW_ID, "polling-run", 3, polling_gate)
    page.reload()
    expand_durable_history(page)
    key = ("user", DURABLE_WORKFLOW_ID, "polling-run")
    expect(page.get_by_text("Heartbeat polling reached a new approval gate.", exact=True)).to_be_visible(timeout=7000)
    assert 3 <= ui.runtime_get_count[key] <= 5
    leave_workflow_runs(page, "Durable approval workflow")
    stopped_at = ui.runtime_get_count[key]
    page.wait_for_timeout(2600)
    assert ui.runtime_get_count[key] == stopped_at
