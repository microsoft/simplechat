# test_v2_group_workspace_shell.py
"""
Real-SPA group selection, navigation, scope, and draft safety.
Version: 0.261.323
Implemented in: 0.261.127
Updated for the current documents readiness gate: 1.0.336 (the bootstrap reports documents_available,
without which the SPA offers no Upload, upload explanation or Documents composer control), and a
failed workflow read announces the workbench's own retry sentence.
The workflow search test counts list reads once the list is on the page: 1.0.336
Group workflow member run/cancel, status gates, delete, and search coverage: 0.261.178
The workflow editor takes focus and hands it back to Edit on close: 0.261.188
A failed workflow read offers a retry and never the empty state: 0.261.188
The Workflows workbench and the routed editor page replace the list rows and the editor dialog: a
workflow's actions belong to its selected detail, the editor is a page that returns focus to the
edited workflow's heading, and a legacy workflow target selects the workflow: 0.261.271
Back navigation waits until the page reports the group draft before pressing Back: 1.0.336
"""

import copy

import pytest
from playwright.sync_api import expect

from ui_tests.fixtures.group_workspace import (
    connect_options, group_context, group_ui,  # noqa: F401
)
from ui_tests.fixtures.v2_documents_ready import documents_ready_bootstrap  # noqa: F401
from ui_tests.fixtures.workspace_authoring import ORIGIN
from ui_tests.fixtures.workflow_workbench import (
    create_workflow,
    select_workflow,
    workflow_detail,
    workflow_editor,
    workflow_row,
)


pytestmark = [pytest.mark.ui, pytest.mark.usefixtures("documents_ready_bootstrap")]


def section(page, label):
    opener = page.get_by_role("button", name="Workspace sections", exact=True)
    if opener.is_visible():
        opener.click()
    page.get_by_role("navigation", name="Workspace sections", exact=True).get_by_role("link", name=label, exact=True).click()


def activate(ui, group_id="group-a"):
    ui.page.get_by_role("combobox", name="Group workspace", exact=True).select_option(group_id)
    expect(ui.page).to_have_url(f"{ORIGIN}/v2/groups/{group_id}")
    expect(ui.page.get_by_text("About this group", exact=True)).to_be_visible()


@pytest.mark.parametrize("theme,width,height", [
    ("light", 1440, 900), ("dark", 1440, 900), ("light", 390, 844), ("dark", 390, 844),
])
def test_group_selection_populates_shared_shell_without_personal_data(group_ui, theme, width, height):
    ui = group_ui
    ui.open("/groups", theme=theme, width=width, height=height)
    expect(ui.page.get_by_text("Choose a group workspace", exact=True)).to_be_visible()
    assert not [entry for entry in ui.writes if entry.path == "/api/groups/setActive"]
    activate(ui)
    expect(ui.page.get_by_text("Research group owner · owner@example.test", exact=True)).to_be_visible()
    expect(ui.page.get_by_text("Role: Owner", exact=True)).to_be_visible()
    expect(ui.page.get_by_text("Status: Active", exact=True)).to_be_visible()
    section(ui.page, "Documents")
    expect(ui.page.get_by_role("searchbox", name="Search documents. Press Enter to search immediately.", exact=True)).to_be_visible()
    # The Owner's server-computed document_management offers upload, so the native command renders
    # in group scope while nothing personal is read.
    expect(ui.page.get_by_role("button", name="Upload", exact=True)).to_be_visible()
    expect(ui.page.get_by_role("button", name="Open classic tools for group documents", exact=True)).to_have_count(0)
    assert not [entry for entry in ui.requests if entry.path.startswith("/api/documents") or entry.path in ("/api/user/plugins", "/api/user/agents")]
    section(ui.page, "Overview")
    ui.assert_no_overflow()


def test_saved_selection_and_off_page_group_resolve_without_an_arbitrary_default(group_ui):
    ui = group_ui
    ui.groups = {
        f"group-{index}": group_context(f"group-{index}", f"Workspace {index:04d}")
        for index in range(1, 1002)
    }
    ui.active_group = "group-1001"
    ui.open("/groups")
    expect(ui.page).to_have_url(f"{ORIGIN}/v2/groups/group-1001")
    expect(ui.page.get_by_role("combobox", name="Group workspace")).to_have_value("group-1001")
    expect(ui.page.get_by_text("Workspace 1001 owner · owner@example.test", exact=True)).to_be_visible()
    assert not [entry for entry in ui.writes if entry.path == "/api/groups/setActive"]
    list_reads = [entry for entry in ui.requests if entry.path == "/api/groups"]
    assert list_reads and all(entry.query["page_size"] == ["25"] for entry in list_reads)
    ui.page.get_by_role("searchbox", name="Search your groups", exact=True).fill("Workspace 0999")
    expect(ui.page.get_by_role("option", name="Workspace 0999", exact=True)).to_have_count(1)
    expect(ui.page.get_by_role("combobox", name="Group workspace")).to_have_value("group-1001")
    assert any(entry.query.get("search") == ["Workspace 0999"] for entry in ui.requests if entry.path == "/api/groups")


def test_failed_activation_keeps_previous_page_and_does_not_load_target_resources(group_ui):
    ui = group_ui
    ui.active_group = "group-a"
    ui.open("/groups/group-a/actions")
    expect(ui.page.get_by_role("button", name="New Call agent action", exact=True)).to_be_visible()
    ui.reject_next("PATCH", "/api/groups/setActive", status=403, error="Denied selection.")
    ui.page.get_by_role("combobox", name="Group workspace").select_option("group-b")
    expect(ui.page.get_by_role("alert")).to_contain_text("permission")
    expect(ui.page).to_have_url(f"{ORIGIN}/v2/groups/group-a/actions")
    expect(ui.page.get_by_role("combobox", name="Group workspace")).to_have_value("group-a")
    assert not [entry for entry in ui.requests if entry.path.startswith("/api/group/") and entry.query.get("group_id") == ["group-b"]]
    assert not [entry for entry in ui.requests if entry.path.startswith("/api/groups/group-b/actions")], (
        "A failed activation must not load the target group's native actions."
    )


def test_partial_switch_has_explicit_read_only_recovery_without_replaying_patch(group_ui):
    ui = group_ui
    ui.active_group = "group-a"
    ui.open("/groups/group-a")
    ui.reject_next("GET", "/api/v2/scope")
    ui.page.get_by_role("combobox", name="Group workspace").select_option("group-b")
    expect(ui.page.get_by_role("button", name="Refresh workspace selection", exact=True)).to_be_visible()
    expect(ui.page.get_by_role("combobox", name="Group workspace")).to_be_disabled()
    patches = [entry for entry in ui.writes if entry.path == "/api/groups/setActive"]
    assert len(patches) == 1
    ui.page.get_by_role("button", name="Refresh workspace selection", exact=True).click()
    expect(ui.page).to_have_url(f"{ORIGIN}/v2/groups/group-b")
    expect(ui.page.get_by_text("Role: Member", exact=True)).to_be_visible()
    assert len([entry for entry in ui.writes if entry.path == "/api/groups/setActive"]) == 1


@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
def test_group_switch_uses_scope_confirmation_without_another_bootstrap(group_ui, width, height):
    ui = group_ui
    ui.active_group = "group-a"
    ui.open("/groups/group-a", width=width, height=height)
    expect(ui.page.get_by_text("About this group", exact=True)).to_be_visible()
    before = len([entry for entry in ui.requests if entry.path == "/api/v2/bootstrap"])
    ui.page.get_by_role("combobox", name="Group workspace").select_option("group-b")
    expect(ui.page).to_have_url(f"{ORIGIN}/v2/groups/group-b")
    expect(ui.page.get_by_text("Role: Member", exact=True)).to_be_visible()
    expect(ui.page.get_by_role("combobox", name="Group workspace")).to_have_value("group-b")
    assert len([entry for entry in ui.requests if entry.path == "/api/v2/bootstrap"]) == before
    assert len([entry for entry in ui.requests if entry.path == "/api/v2/scope"]) == 1
    assert len([entry for entry in ui.writes if entry.path == "/api/groups/setActive"]) == 1
    ui.assert_no_overflow()

def test_group_delegation_editing_and_navigation_keep_the_correct_scope(group_ui):
    ui = group_ui
    ui.open("/groups/group-a/actions")
    ui.page.get_by_role("button", name="New Call agent action", exact=True).click()
    ui.page.get_by_label("Action name", exact=True).fill("Team delegate")
    expect(ui.page.get_by_role("combobox", name="Group workspace")).to_be_disabled()
    section(ui.page, "Overview")
    expect(ui.page.get_by_role("dialog", name="Discard unsaved changes?")).to_be_visible()
    ui.page.get_by_role("button", name="Keep editing", exact=True).click()
    expect(ui.page.get_by_label("Action name", exact=True)).to_have_value("Team delegate")
    ui.page.get_by_label("Target agent", exact=True).select_option(label="Group reviewer · group · local")
    ui.page.get_by_role("button", name="Save Call agent action", exact=True).click()
    expect(ui.page.get_by_text("Call agent action saved.", exact=True)).to_be_visible()
    writes = [entry for entry in ui.writes if entry.path == "/api/group/plugins"]
    assert writes[-1].query == {"group_id": ["group-a"]}
    assert ui.group_actions["group-a"][-1]["displayName"] == "Team delegate"
    ui.page.get_by_role("button", name="Edit Call agent action Team delegate", exact=True).click()
    ui.page.get_by_label("Action name", exact=True).fill("Team renamed")
    ui.page.get_by_role("button", name="Save Call agent action", exact=True).click()
    expect(ui.page.get_by_text("Team renamed", exact=True)).to_be_visible()
    assert ui.writes[-1].method == "PATCH"
    assert ui.writes[-1].query == {"group_id": ["group-a"]}
    ui.page.get_by_role("button", name="Attach Call agent actions to Local caller", exact=True).click()
    ui.page.get_by_role("checkbox", name="Team renamed").check()
    ui.page.get_by_role("button", name="Save bindings", exact=True).click()
    expect(ui.page.get_by_text("Call agent bindings saved.", exact=True)).to_be_visible()
    assert ui.writes[-1].path == "/api/group/agents/caller/agent-actions"
    assert ui.writes[-1].query == {"group_id": ["group-a"]}
    ui.page.get_by_role("combobox", name="Group workspace").select_option("group-b")
    expect(ui.page).to_have_url(f"{ORIGIN}/v2/groups/group-b/actions")
    expect(ui.page.get_by_text("Read-only access.", exact=False)).to_be_visible()
    expect(ui.page.get_by_role("button", name="New Call agent action", exact=True)).to_have_count(0)


def test_owner_only_catalog_can_deny_group_management(group_ui):
    ui = group_ui
    ui.delegation_manage = False
    ui.open("/groups/group-a/actions")
    expect(ui.page.get_by_text("Read-only access.", exact=False)).to_be_visible()
    expect(ui.page.get_by_role("button", name="New Call agent action", exact=True)).to_have_count(0)
    assert not [entry for entry in ui.writes if entry.path.startswith("/api/group/")]


def test_group_action_delete_preserves_callers(group_ui):
    ui = group_ui
    before = copy.deepcopy(ui.group_agents)
    ui.open("/groups/group-a/actions")
    ui.page.get_by_role("button", name="Delete Call agent action Call group reviewer", exact=True).click()
    assert not [entry for entry in ui.writes if entry.method == "DELETE"]
    ui.page.get_by_role("button", name="Confirm delete", exact=True).click()
    expect(ui.page.get_by_text("Call agent action deleted.", exact=False)).to_be_visible()
    assert ui.group_agents == before
    assert ui.writes[-1].path == "/api/group/plugins/group-call"
    assert ui.writes[-1].query == {"group_id": ["group-a"]}


def test_native_workflows_and_read_only_roles(group_ui):
    ui = group_ui
    ui.open("/groups/group-a/workflows")
    expect(workflow_row(ui.page, "Review group files")).to_be_visible()
    select_workflow(ui.page, "Review group files")
    ui.page.get_by_role("button", name="Run Review group files", exact=True).click()
    expect(ui.page.get_by_role("button", name="Cancel Review group files", exact=True)).to_be_visible()
    assert ui.writes[-1].query == {"group_id": ["group-a"]}
    ui.page.get_by_role("button", name="Cancel Review group files", exact=True).click()
    expect(ui.page.get_by_role("button", name="Run Review group files", exact=True)).to_be_visible()
    editor = create_workflow(ui.page)
    ui.page.get_by_label("Workflow name", exact=True).fill("Unsaved group workflow")
    expect(ui.page.get_by_role("combobox", name="Group workspace")).to_be_disabled()
    editor.get_by_role("button", name="Cancel", exact=True).click()
    ui.page.get_by_role("dialog", name="Discard unsaved changes?", exact=True).get_by_role(
        "button", name="Discard changes", exact=True
    ).click()
    expect(editor).to_have_count(0)
    ui.page.get_by_role("combobox", name="Group workspace").select_option("group-b")
    expect(ui.page).to_have_url(f"{ORIGIN}/v2/groups/group-b/workflows")
    expect(ui.page.get_by_role("button", name="Create workflow", exact=True)).to_have_count(0)
    expect(ui.page.get_by_role("button", name="Run Review group files", exact=True)).to_be_visible()


def test_a_member_runs_and_cancels_a_group_workflow_but_cannot_manage_it(group_ui):
    ui = group_ui
    ui.open("/groups/group-b/workflows")
    expect(ui.page.get_by_role("button", name="Create workflow", exact=True)).to_have_count(0)
    # A workflow's actions are drawn only in its selected detail, so select it first.
    select_workflow(ui.page, "Review group files")
    expect(ui.page.get_by_role("button", name="Delete Review group files", exact=True)).to_have_count(0)
    expect(ui.page.get_by_role("button", name="Edit Review group files", exact=True)).to_have_count(0)
    expect(ui.page.get_by_role("button", name="View Review group files", exact=True)).to_be_visible()

    ui.page.get_by_role("button", name="Run Review group files", exact=True).click()
    run_requests = [
        entry for entry in ui.writes
        if entry.method == "POST" and entry.path == "/api/group/workflows/workflow-1/run"
    ]
    assert len(run_requests) == 1
    assert run_requests[0].query == {"group_id": ["group-b"]}
    expect(ui.page.get_by_role("button", name="Cancel Review group files", exact=True)).to_be_visible()

    ui.page.get_by_role("button", name="Cancel Review group files", exact=True).click()
    cancel_requests = [
        entry for entry in ui.writes
        if entry.method == "POST" and entry.path == "/api/group/workflows/workflow-1/cancel"
    ]
    assert len(cancel_requests) == 1
    assert cancel_requests[0].query == {"group_id": ["group-b"]}
    expect(ui.page.get_by_role("button", name="Run Review group files", exact=True)).to_be_visible()


@pytest.mark.parametrize("status", ["locked", "upload_disabled"])
def test_group_workflow_controls_are_read_only_when_owner_group_is_not_active(group_ui, status):
    ui = group_ui
    ui.groups["group-a"] = group_context("group-a", "Research group", role="Owner", status=status)
    ui.open("/groups/group-a/workflows")
    # A workflow's actions are drawn only in its selected detail, so select it first.
    select_workflow(ui.page, "Review group files")
    expect(ui.page.get_by_role("button", name="Run Review group files", exact=True)).to_have_count(0)
    expect(ui.page.get_by_role("button", name="Cancel Review group files", exact=True)).to_have_count(0)
    expect(ui.page.get_by_role("button", name="Create workflow", exact=True)).to_have_count(0)
    expect(ui.page.get_by_role("button", name="Delete Review group files", exact=True)).to_have_count(0)
    expect(ui.page.get_by_role("button", name="Edit Review group files", exact=True)).to_have_count(0)
    expect(ui.page.get_by_role("button", name="View Review group files", exact=True)).to_be_visible()


def test_a_manager_deletes_a_group_workflow(group_ui):
    ui = group_ui
    ui.open("/groups/group-a/workflows")
    select_workflow(ui.page, "Review group files")
    ui.page.get_by_role("button", name="Delete Review group files", exact=True).click()
    ui.page.get_by_role("button", name="Delete", exact=True).click()
    delete_requests = [
        entry for entry in ui.writes
        if entry.method == "DELETE" and entry.path == "/api/group/workflows/workflow-1"
    ]
    assert len(delete_requests) == 1
    assert delete_requests[0].query == {"group_id": ["group-a"]}
    expect(ui.page.get_by_text("Review group files", exact=True)).to_have_count(0)
    expect(ui.page.get_by_text("No workflows yet", exact=True)).to_be_visible()


def test_group_workflow_search_filters_by_name_and_description(group_ui):
    ui = group_ui
    ui.workflows["group-a"].append({
        "id": "workflow-2",
        "name": "Quarterly audit",
        "definition_version": 2,
        "description": "Find calibration gaps across approved sources.",
        "status": "idle",
        "task_prompt": "Audit the selected files.",
        "group_id": "group-a",
        "durable_execution": True,
        "runner_type": "model",
        "trigger_type": "manual",
    })
    ui.open("/groups/group-a/workflows")
    # Count the list reads once the list they fill is on the page.
    expect(workflow_row(ui.page, "Review group files")).to_be_visible()
    list_reads = [entry for entry in ui.requests if entry.method == "GET" and entry.path == "/api/group/workflows"]
    assert len(list_reads) == 1

    search = ui.page.get_by_role("searchbox", name="Search workflows", exact=True)
    search.fill("review group")
    expect(workflow_row(ui.page, "Review group files")).to_be_visible()
    expect(ui.page.get_by_text("Quarterly audit", exact=True)).to_have_count(0)
    search.fill("CALIBRATION")
    expect(ui.page.get_by_text("Review group files", exact=True)).to_have_count(0)
    expect(workflow_row(ui.page, "Quarterly audit")).to_be_visible()
    # The detail follows the filter: the only visible workflow is the one shown.
    expect(workflow_detail(ui.page, "Quarterly audit")).to_be_visible()
    search.fill("not present")
    expect(ui.page.get_by_text("No workflows match your search", exact=True)).to_be_visible()
    search.fill("")
    expect(workflow_row(ui.page, "Review group files")).to_be_visible()
    expect(workflow_row(ui.page, "Quarterly audit")).to_be_visible()
    assert len([entry for entry in ui.requests if entry.method == "GET" and entry.path == "/api/group/workflows"]) == 1


def test_the_workflow_editor_takes_focus_and_returns_it_to_the_workflow(group_ui):
    """Edit opens the editor page with focus on its title, and leaving it returns focus to the edited
    workflow's heading in the workbench, where Edit is the next stop (M11, WCAG 2.4.3). Until
    0.261.271 the editor was a dialog that handed focus back to Edit itself."""
    ui = group_ui
    ui.open("/groups/group-a/workflows")
    detail = select_workflow(ui.page, "Review group files")
    edit = detail.get_by_role("button", name="Edit Review group files", exact=True)
    edit.focus()
    ui.page.keyboard.press("Enter")
    editor = workflow_editor(ui.page)
    expect(editor).to_be_visible()
    expect(ui.page).to_have_url(f"{ORIGIN}/v2/groups/group-a/workflows/workflow-1")
    expect(editor.get_by_role("heading", name="Review group files", level=2)).to_be_focused()
    editor.get_by_role("button", name="Cancel", exact=True).focus()
    ui.page.keyboard.press("Enter")
    expect(editor).to_have_count(0)
    expect(ui.page).to_have_url(f"{ORIGIN}/v2/groups/group-a/workflows?workflow_id=workflow-1")
    heading = workflow_detail(ui.page, "Review group files").get_by_role("heading", name="Review group files", level=3)
    expect(heading).to_be_focused()
    ui.page.keyboard.press("Tab")
    expect(ui.page.get_by_role("button", name="Run Review group files", exact=True)).to_be_focused()


def test_a_failed_workflow_read_offers_a_retry_and_never_the_empty_state(group_ui):
    """A failed list read is not an empty list: the error is announced with a retry, and neither "No
    workflows yet" nor its Create workflow stands in for workflows that couldn't be read (M11)."""
    ui = group_ui
    failure = "The service is temporarily unavailable."
    ui.reject_next("GET", "/api/group/workflows", status=500, error=failure)
    ui.open("/groups/group-a/workflows")
    # The workbench announces its own sentence for a failed read rather than the server's.
    alert = ui.page.get_by_role("alert").filter(
        has_text="Could not refresh workflows. Status and actions are unavailable until you retry."
    )
    expect(alert).to_be_visible()
    expect(ui.page.get_by_text("No workflows yet", exact=True)).to_have_count(0)
    # Only the header's Create workflow remains: the empty state's invitation is gone with it.
    expect(ui.page.get_by_role("button", name="Create workflow", exact=True)).to_have_count(1)
    alert.get_by_role("button", name="Retry workflows", exact=True).click()
    expect(workflow_row(ui.page, "Review group files")).to_be_visible()
    expect(alert).to_have_count(0)


def test_refocus_retains_dirty_draft_and_blocks_saving_until_access_is_confirmed(group_ui):
    ui = group_ui
    ui.active_group = "group-a"
    ui.open("/groups/group-a/actions")
    ui.page.get_by_role("button", name="New Call agent action", exact=True).click()
    ui.page.get_by_label("Action name", exact=True).fill("Retained draft")
    ui.page.get_by_label("Target agent", exact=True).select_option(label="Group reviewer · group · local")
    ui.reject_next("GET", "/api/v2/workspaces/group/group-a")
    ui.page.evaluate("window.dispatchEvent(new Event('focus'))")
    expect(ui.page.get_by_role("alert")).to_contain_text("Your changes are kept")
    expect(ui.page.get_by_label("Action name", exact=True)).to_have_value("Retained draft")
    expect(ui.page.get_by_role("button", name="Save Call agent action", exact=True)).to_be_disabled()
    ui.page.get_by_role("button", name="Retry workspace details", exact=True).click()
    expect(ui.page.get_by_role("button", name="Save Call agent action", exact=True)).to_be_enabled()
    expect(ui.page.get_by_label("Action name", exact=True)).to_have_value("Retained draft")


def test_disabled_and_revoked_workspaces_do_not_fetch_resources(group_ui):
    ui = group_ui
    ui.group_enabled = False
    ui.open("/groups/group-a")
    expect(ui.page.get_by_text("Group workspaces are not enabled", exact=True)).to_be_visible()
    assert not [entry for entry in ui.requests if entry.path == "/api/groups" or entry.path.startswith("/api/v2/workspaces/")]


def test_missing_group_is_an_error_not_a_fallback_to_the_active_group(group_ui):
    ui = group_ui
    ui.active_group = "group-a"
    ui.open("/groups/missing")
    expect(ui.page.get_by_role("alert")).to_contain_text("no longer exists")
    expect(ui.page).to_have_url(f"{ORIGIN}/v2/groups/missing")
    assert not [entry for entry in ui.writes if entry.path == "/api/groups/setActive"]


def test_membership_revocation_clears_the_selected_resources(group_ui):
    ui = group_ui
    ui.active_group = "group-a"
    ui.open("/groups/group-a/actions")
    expect(ui.page.get_by_role("button", name="New Call agent action", exact=True)).to_be_visible()
    expect(ui.page.locator('[data-testid="workspace-action"]')).not_to_have_count(0)
    ui.denied_groups.add("group-a")
    ui.page.evaluate("window.dispatchEvent(new Event('focus'))")
    expect(ui.page.get_by_role("alert")).to_contain_text("permission")
    expect(ui.page.get_by_role("button", name="New Call agent action", exact=True)).to_have_count(0)
    expect(ui.page.get_by_text("Call group reviewer", exact=True)).to_have_count(0)
    expect(ui.page.locator('[data-testid="workspace-action"]')).to_have_count(0)


def test_group_labels_render_as_text_not_markup(group_ui):
    ui = group_ui
    text = '<img src=x onerror="window.groupLabelExecuted=true">'
    ui.groups["group-a"]["workspace"].update({"name": text, "description": text})
    ui.open("/groups/group-a")
    description = ui.page.locator("dd").filter(has_text=text)
    expect(description).to_be_visible()
    expect(description).to_have_text(text)
    executed = ui.page.evaluate("window.groupLabelExecuted === true")
    assert executed is False
    assert not ui.unexpected_requests


def test_settings_activation_refreshes_catalogs_and_restores_in_group_page(group_ui):
    ui = group_ui
    ui.open("/settings?tab=groups")
    item = ui.page.get_by_role("listitem").filter(has_text="Research group")
    item.get_by_role("button", name="Set active", exact=True).click()
    expect(item.get_by_text("Active", exact=True)).to_be_visible()
    assert any(entry.path == "/api/v2/bootstrap" for entry in ui.requests)
    ui.page.get_by_role("link", name="Group Workspaces", exact=True).click()
    expect(ui.page).to_have_url(f"{ORIGIN}/v2/groups/group-a")
    expect(ui.page.get_by_text("Research group owner · owner@example.test", exact=True)).to_be_visible()


def test_back_navigation_can_keep_or_discard_a_group_draft(group_ui):
    ui = group_ui
    ui.open("/groups")
    activate(ui)
    section(ui.page, "Actions")
    ui.page.get_by_role("button", name="New Call agent action", exact=True).click()
    ui.page.get_by_label("Action name", exact=True).fill("Back navigation draft")
    # The editor shows before the page learns it is dirty: the Call agent editor reports its draft in
    # an effect, and the page's leave guard reads that flag only after the page renders again. Back
    # pressed in between leaves with no prompt. The page's own notice renders from the same flag in
    # that render, so press Back once it shows.
    expect(ui.page.get_by_text("Save or cancel your group changes before switching groups.", exact=True)).to_be_visible()
    ui.page.go_back()
    expect(ui.page.get_by_role("dialog", name="Discard unsaved changes?", exact=True)).to_be_visible()
    ui.page.get_by_role("button", name="Keep editing", exact=True).click()
    expect(ui.page.get_by_label("Action name", exact=True)).to_have_value("Back navigation draft")
    section(ui.page, "Overview")
    ui.page.get_by_role("button", name="Discard changes", exact=True).click()
    expect(ui.page).to_have_url(f"{ORIGIN}/v2/groups/group-a")
    assert not [entry for entry in ui.writes if entry.path.startswith("/api/group/")]


def test_legacy_workflow_target_survives_restore_but_not_a_group_switch(group_ui):
    """A legacy `?workflow_id=` survives the restore that resolves the group and selects that
    workflow in the workbench (until 0.261.271 it opened the editor dialog); a group switch drops it."""
    ui = group_ui
    ui.active_group = "group-a"
    # Listed first, so selecting workflow-1 proves the target was honoured, not the default.
    ui.workflows["group-a"].insert(0, {
        "id": "workflow-2",
        "name": "Quarterly audit",
        "definition_version": 2,
        "description": "Find calibration gaps across approved sources.",
        "status": "idle",
        "task_prompt": "Audit the selected files.",
        "group_id": "group-a",
        "durable_execution": True,
        "runner_type": "model",
        "trigger_type": "manual",
    })
    ui.open("/groups?workflow_id=workflow-1")
    expect(ui.page).to_have_url(f"{ORIGIN}/v2/groups/group-a/workflows?workflow_id=workflow-1")
    expect(workflow_row(ui.page, "Review group files")).to_have_attribute("aria-pressed", "true")
    expect(workflow_row(ui.page, "Quarterly audit")).to_have_attribute("aria-pressed", "false")
    detail = workflow_detail(ui.page, "Review group files")
    expect(detail.get_by_role("heading", name="Review group files", level=3)).to_be_focused()
    expect(detail.get_by_role("tab", name="Overview", exact=True)).to_have_attribute("aria-selected", "true")
    expect(workflow_editor(ui.page)).to_have_count(0)
    expect(ui.page.get_by_role("dialog")).to_have_count(0)
    ui.page.get_by_role("combobox", name="Group workspace").select_option("group-b")
    expect(ui.page).to_have_url(f"{ORIGIN}/v2/groups/group-b/workflows")
    expect(workflow_editor(ui.page)).to_have_count(0)
    expect(ui.page.get_by_role("dialog")).to_have_count(0)


def test_group_selection_does_not_block_its_own_restore_navigation(group_ui):
    ui = group_ui
    ui.open("/groups")
    ui.page.evaluate("""() => {
        window.unexpectedGroupDialog = false;
        window.groupDialogObserver = new MutationObserver(() => {
            if (document.querySelector('dialog[open]')) window.unexpectedGroupDialog = true;
        });
        window.groupDialogObserver.observe(document.body, {
            childList: true, subtree: true, attributes: true, attributeFilter: ['open'],
        });
    }""")
    try:
        activate(ui)
        expect(ui.page.get_by_role("dialog")).to_have_count(0)
        unexpected = ui.page.evaluate("window.unexpectedGroupDialog")
        assert unexpected is False
    finally:
        ui.page.evaluate("window.groupDialogObserver.disconnect()")
