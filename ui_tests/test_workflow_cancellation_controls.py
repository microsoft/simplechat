# test_workflow_cancellation_controls.py
"""
UI test for workflow cancellation controls.
Version: 1.0.405
Implemented in: 0.250.062
Updated for the current classic workflow modules: the modules they now import are served from the application: 1.0.336

This test ensures personal and group workflow views expose a cancel control for
active runs, send the cancellation request to the scoped API, and keep the
control disabled while cancellation is in progress. From 1.0.330 it also covers the
activity page's "Searched: nothing returned" state of a tool call.
"""

from pathlib import Path
from urllib.parse import urlparse

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_MODULE = REPO_ROOT / "application" / "single_app" / "static" / "js" / "workspace" / "workspace_workflows.js"
ACTIVITY_MODULE = REPO_ROOT / "application" / "single_app" / "static" / "js" / "workflow" / "workflow-activity.js"
HARNESS_ORIGIN = "http://workflow-cancellation.test"
STATIC_JS = REPO_ROOT / "application" / "single_app" / "static" / "js"
# Modules the workflow pages now import that import nothing themselves, served as they are:
# the Microsoft 365 run-as control and the run completeness summary.
REAL_MODULES = ("workspace/workspace-m365-workflows.js", "workflow/completeness.js")

TOAST_MODULE = """
export function showToast(message) {
    const element = document.createElement('div');
    element.setAttribute('role', 'alert');
    element.textContent = message;
    document.body.appendChild(element);
}
"""
DOCUMENTS_MODULE = "export async function ensureDocumentPickerReady() { return null; } export function setEffectiveScopes() {}"
VIEW_UTILS_MODULE = """
export function escapeHtml(value) {
    return String(value || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/\"/g, '&quot;').replace(/'/g, '&#39;');
}
export function truncateDescription(value, maxLength) {
    return String(value || '').slice(0, Number(maxLength) || 0);
}
export function setupViewToggle() {}
export function switchViewContainers() {}
"""


def _require_playwright():
    return pytest.importorskip("playwright.sync_api", reason="Install Playwright to run workflow cancellation UI tests.")


def _scope_api_base(scope):
    return "/api/group/workflows" if scope == "group" else "/api/user/workflows"


def _active_workflow(status):
    return {
        "id": "workflow-active",
        "name": "Active Workflow",
        "description": "A workflow that is currently running.",
        "task_prompt": "Continue processing until cancelled.",
        "runner_type": "model",
        "trigger_type": "manual",
        "is_enabled": True,
        "status": status,
        "active_run_id": "run-active",
        "last_run_status": status,
        "last_run_started_at": "2026-07-27T12:00:00+00:00",
        "conversation_id": "conversation-active",
        "alert_priority": "none",
    }


def _workspace_harness_html(scope):
    api_base = _scope_api_base(scope)
    active_group_function = "getActiveGroupId: () => 'group-1'," if scope == "group" else "getActiveGroupId: () => '',"
    return f"""<!doctype html>
<html>
<head><meta charset="utf-8"></head>
<body>
    <script>
        window.workflowWorkspaceConfig = {{
            scope: "{scope}",
            apiBase: "{api_base}",
            activityScope: "{scope}",
            {active_group_function}
        }};
        window.documentActionCapabilities = {{}};
        window.urlAccessSettings = {{}};
    </script>
    <div id="workflows-list-view"><table><tbody id="workflows-table-body"></tbody></table></div>
    <div id="workflows-grid-view"></div>
    <input id="workflows-search" type="search">
    <div id="workflows-summary"></div>
    <script type="module" src="/static/js/workspace/workspace_workflows.js"></script>
</body>
</html>"""


def _activity_harness_html():
    return """<!doctype html>
<html>
<head><meta charset="utf-8"></head>
<body>
    <script>window.EventSource = class { close() {} };</script>
    <main id="main-content">
        <div class="workflow-activity-page">
            <h1 id="workflow-activity-title"></h1>
            <span id="workflow-activity-status"></span>
            <p id="workflow-activity-caption"></p>
            <a id="workflow-activity-conversation-link" class="d-none" href="#">Open workflow</a>
            <button id="workflow-activity-cancel-btn" type="button" class="d-none"><i></i><span>Cancel run</span></button>
            <button id="workflow-activity-refresh-btn" type="button">Refresh</button>
            <button id="workflow-activity-response-toggle" type="button" class="d-none"><i></i><span id="workflow-activity-response-toggle-label"></span></button>
            <div id="workflow-activity-response" class="d-none"></div>
            <div id="workflow-activity-stat-run"></div>
            <div id="workflow-activity-stat-total"></div>
            <div id="workflow-activity-stat-tools"></div>
            <div id="workflow-activity-stat-started"></div>
            <div id="workflow-activity-empty"></div>
            <div id="workflow-activity-timeline-viewport"><div id="workflow-activity-timeline"></div></div>
            <h2 id="workflow-activity-detail-title"></h2>
            <div id="workflow-activity-detail-meta"></div>
            <p id="workflow-activity-detail-summary"></p>
            <div id="workflow-activity-pending-action-controls" class="d-none"></div>
            <pre id="workflow-activity-detail-text"></pre>
            <div id="workflow-activity-event-history"></div>
        </div>
    </main>
    <script type="module" src="/static/js/workflow/workflow-activity.js"></script>
</body>
</html>"""


def _serve_module(module):
    body = (STATIC_JS / module).read_text(encoding="utf-8")
    return lambda route: route.fulfill(status=200, content_type="text/javascript", body=body)


def _route_real_modules(page):
    for module in REAL_MODULES:
        page.route(f"**/static/js/{module}", _serve_module(module))


def _route_workspace_modules(page):
    _route_real_modules(page)
    page.route(
        "**/static/js/workspace/workspace_workflows.js",
        lambda route: route.fulfill(status=200, content_type="text/javascript", body=WORKSPACE_MODULE.read_text(encoding="utf-8")),
    )
    page.route(
        "**/static/js/agents_common.js",
        lambda route: route.fulfill(
            status=200, content_type="text/javascript",
            body="export function isChatModelAvailable() { return true; }",
        ),
    )
    page.route(
        "**/static/js/chat/chat-toast.js",
        lambda route: route.fulfill(status=200, content_type="text/javascript", body=TOAST_MODULE),
    )
    page.route(
        "**/static/js/chat/chat-documents.js",
        lambda route: route.fulfill(status=200, content_type="text/javascript", body=DOCUMENTS_MODULE),
    )
    page.route(
        "**/static/js/workspace/view-utils.js",
        lambda route: route.fulfill(status=200, content_type="text/javascript", body=VIEW_UTILS_MODULE),
    )


def _serve_script(path):
    """A route handler for one script; Playwright passes a second parameter, so it takes only the route."""
    body = path.read_text(encoding="utf-8")
    return lambda route: route.fulfill(status=200, content_type="text/javascript", body=body)


def _route_activity_modules(page):
    """The activity page's own module and the ones it imports, as they are."""
    scripts = ACTIVITY_MODULE.parents[1]
    for path in (ACTIVITY_MODULE, ACTIVITY_MODULE.with_name("completeness.js"), scripts / "tool-call-outcome.js"):
        page.route(
            f"**/static/js/{path.relative_to(scripts).as_posix()}",
            _serve_script(path),
        )


@pytest.mark.ui
@pytest.mark.parametrize("scope", ["personal", "group"])
@pytest.mark.parametrize("initial_state", ["running", "queued", "waiting_approval", "waiting_output", "waiting_recovery", "paused"])
def test_shared_workspace_cancel_control_uses_scoped_api(scope, initial_state):
    """Validate active personal and group workflow rows issue scoped cancel requests."""
    playwright_sync = _require_playwright()
    expect = playwright_sync.expect
    cancel_paths = []
    state = {"status": "idle" if initial_state == "queued" else initial_state}
    api_base = _scope_api_base(scope)

    def api_handler(route):
        request = route.request
        path = urlparse(request.url).path
        if request.method == "GET" and path == api_base:
            workflow = _active_workflow(state["status"])
            if state["status"] == "idle":
                workflow["active_run_id"] = ""
            route.fulfill(status=200, content_type="application/json", json={"workflows": [workflow]})
            return
        if request.method == "POST" and path == f"{api_base}/workflow-active/run":
            state["status"] = "queued"
            route.fulfill(status=202, content_type="application/json", json={
                "success": True, "workflow": _active_workflow("queued"),
                "run": {"id": "run-active", "status": "queued", "durable_execution": True},
            })
            return
        if request.method == "POST" and path == f"{api_base}/workflow-active/cancel":
            cancel_paths.append(path)
            state["status"] = "cancelling"
            route.fulfill(
                status=202,
                content_type="application/json",
                json={"success": True, "workflow": _active_workflow("cancelling"), "run": {"id": "run-active", "status": "cancelling"}},
            )
            return
        route.fulfill(status=404, content_type="application/json", json={"error": f"Unexpected API request: {path}"})

    playwright_manager = playwright_sync.sync_playwright().start()
    browser = playwright_manager.chromium.launch()
    context = browser.new_context()
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    _route_workspace_modules(page)
    page.route("**/api/**", api_handler)
    page.route(
        f"{HARNESS_ORIGIN}/",
        lambda route: route.fulfill(status=200, content_type="text/html", body=_workspace_harness_html(scope)),
    )

    try:
        page.goto(f"{HARNESS_ORIGIN}/", wait_until="domcontentloaded")
        workflow_row = page.locator("#workflows-table-body tr").filter(has_text="Active Workflow")
        if initial_state == "queued":
            workflow_row.get_by_role("button", name="Run workflow", exact=True).click()
            expect(page.get_by_role("alert").filter(has_text="Workflow queued.")).to_be_visible()
            expect(page.get_by_text("Workflow run completed.", exact=True)).to_have_count(0)
            expect(workflow_row.get_by_role("button", name="Run workflow", exact=True)).to_be_disabled()
        cancel_button = workflow_row.get_by_role("button", name="Cancel workflow run")
        expect(cancel_button).to_be_visible()
        cancel_button.click()

        expect(workflow_row).to_contain_text("Cancelling")
        expect(workflow_row.get_by_role("button", name="Cancel workflow run")).to_be_disabled()
        assert cancel_paths == [f"{api_base}/workflow-active/cancel"]
        assert not errors
    finally:
        context.close()
        browser.close()
        playwright_manager.stop()


@pytest.mark.ui
@pytest.mark.parametrize("scope", ["personal", "group"])
def test_activity_cancel_control_uses_scoped_api(scope):
    """Validate the activity page cancels the exact active personal or group run."""
    playwright_sync = _require_playwright()
    expect = playwright_sync.expect
    cancel_paths = []
    state = {"status": "running"}
    api_base = _scope_api_base(scope)
    activity_api = f"{api_base}/activity"

    def api_handler(route):
        request = route.request
        path = urlparse(request.url).path
        if request.method == "GET" and path == activity_api:
            route.fulfill(
                status=200,
                content_type="application/json",
                json={
                    "workflow": {"id": "workflow-active", "name": "Active Workflow"},
                    "conversation": {"id": "conversation-active"},
                    "run": {"id": "run-active", "status": state["status"], "trigger_source": "manual", "started_at": "2026-07-27T12:00:00+00:00"},
                    "activities": [],
                    "lane_count": 1,
                    "live": state["status"] in {"running", "cancelling"},
                },
            )
            return
        if request.method == "POST" and path == f"{api_base}/workflow-active/runs/run-active/cancel":
            cancel_paths.append(path)
            state["status"] = "cancelling"
            route.fulfill(status=202, content_type="application/json", json={"success": True, "run": {"id": "run-active", "status": "cancelling"}})
            return
        route.fulfill(status=404, content_type="application/json", json={"error": f"Unexpected API request: {path}"})

    playwright_manager = playwright_sync.sync_playwright().start()
    browser = playwright_manager.chromium.launch()
    context = browser.new_context()
    page = context.new_page()
    _route_activity_modules(page)
    page.route("**/api/**", api_handler)
    page.route(
        f"{HARNESS_ORIGIN}/workflow-activity**",
        lambda route: route.fulfill(status=200, content_type="text/html", body=_activity_harness_html()),
    )

    try:
        group_query = "&scope=group&groupId=group-1" if scope == "group" else ""
        page.goto(
            f"{HARNESS_ORIGIN}/workflow-activity?workflowId=workflow-active&runId=run-active{group_query}",
            wait_until="domcontentloaded",
        )
        cancel_button = page.locator("#workflow-activity-cancel-btn")
        expect(cancel_button).to_be_visible()
        cancel_button.click()

        expect(cancel_button).to_be_disabled()
        assert cancel_paths == [f"{api_base}/workflow-active/runs/run-active/cancel"]
    finally:
        context.close()
        browser.close()
        playwright_manager.stop()


@pytest.mark.ui
def test_activity_page_names_a_call_that_found_nothing():
    """A finished call the service answered "not found" is neither Completed nor Failed (1.0.330)."""
    playwright_sync = _require_playwright()
    expect = playwright_sync.expect

    def activity(name, **fields):
        return {
            "id": name, "title": name, "summary": f"Agent executed {name}", "status": "completed", "lane_index": 0,
            "kind": "tool_invocation", "events": [], **fields,
        }

    snapshot = {
        "workflow": {"id": "workflow-active", "name": "Active Workflow"}, "conversation": {"id": "conversation-active"},
        "run": {"id": "run-active", "status": "completed", "trigger_source": "manual"}, "lane_count": 1, "live": False,
        "activities": [
            activity("Reports.search", outcome="not_found"), activity("Reports.saved"),
            activity("Reports.broken", status="failed", outcome="failed"),
        ],
    }
    playwright_manager = playwright_sync.sync_playwright().start()
    browser = playwright_manager.chromium.launch()
    page = browser.new_page()
    _route_activity_modules(page)
    page.route("**/api/**", lambda route: route.fulfill(status=200, content_type="application/json", json=snapshot))
    page.route(
        f"{HARNESS_ORIGIN}/workflow-activity**",
        lambda route: route.fulfill(status=200, content_type="text/html", body=_activity_harness_html()),
    )
    try:
        page.goto(f"{HARNESS_ORIGIN}/workflow-activity?workflowId=workflow-active&runId=run-active")
        badges = page.locator(".workflow-activity-badge")
        expect(badges).to_have_count(3)
        expect(badges.nth(0)).to_contain_text("Searched: nothing returned")
        expect(badges.nth(0)).to_contain_text("The call worked.")
        expect(badges.nth(0)).to_have_attribute("data-outcome", "not_found")
        expect(badges.nth(1)).to_have_text("completed")
        expect(badges.nth(2)).to_have_text("failed")
    finally:
        browser.close()
        playwright_manager.stop()
