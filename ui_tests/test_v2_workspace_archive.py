# test_v2_workspace_archive.py
"""
Browser test for the group archive screens.
Version: 1.0.392
Implemented in: 1.0.392

This test ensures that a group's Owner can ask for an archive and see it through each step, that a
failed package can be retried or stopped, that gaps are listed and only offered to someone who may
accept them, that the panel is absent for people and deployments that can't use it, that Control
Center uses the administrator route and shows where the package is, that an archive someone else
changed first is read again, and that an approver sees the case number and what happens with a legal
hold. It uses the built local bundle with intercepted APIs.
"""

import copy
import re
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect

from ui_tests.fixtures.group_settings import GroupSettingsFixture
from ui_tests.fixtures.v2_documents_ready import documents_ready_bootstrap  # noqa: F401
from ui_tests.test_v2_approvals_dashboard import ApprovalsDashboardFixture
from ui_tests.test_v2_control_center_groups import GroupsFixture


pytestmark = [pytest.mark.ui, pytest.mark.usefixtures("documents_ready_bootstrap")]

SCREENSHOTS = Path(__file__).resolve().parents[1] / "artifacts" / "workspace_archive"
REASON = "Case closed <img src=x onerror=alert(1)>"
FEATURES = {"enable_workspace_archive": True, "enable_workspace_conversation_usage_index": True}
HASH = "9f2c" * 16
EMPTY = {"archive": None, "package": None, "request": None, "legal_hold": "will_be_placed"}
REQUEST = {
    "id": "request-1", "reason": REASON, "case_number": "OIG-2026-7", "legal_hold": "will_be_placed",
    "requested_by": "Olive Owner", "created_at": "2026-12-02T10:00:00+00:00", "expires_at": "2026-12-05T10:00:00+00:00",
}


def standing(state, status="completed", **changes):
    """What the server answers for an approved archive in this state."""
    package = {
        "status": status, "progress": {"percent_complete": 42}, "cancel_requested": False, "stalled": False, "reason": REASON,
        "case_number": "OIG-2026-7", "gap_count": 0, "gaps": [], "file_count": 128,
    }
    archive = {
        "archive_id": "archive-1", "state": state, "started_at": "2026-12-02T12:00:00+00:00",
        "finished_at": "2026-12-02T13:00:00+00:00", "manifest_sha256": HASH if state == "archived" else None,
        "requested_by": {"user_id": "owner", "display_name": "Olive Owner"},
        "approved_by": {"user_id": "adam", "display_name": "Adam Admin"},
        "gaps_accepted_by": None, "gaps_accepted_at": None, "can_accept_gaps": False,
    }
    for name, value in changes.items():
        (package if name in package or name == "location" else archive)[name] = value
    return {"archive": archive, "package": package, "request": None, "legal_hold": "already_placed"}


GAPS = {
    "gap_count": 2,
    "gaps": [{"kind": "documents", "id": "doc-17", "reason": "original_missing"},
             {"kind": "conversations", "id": "conversation-3", "reason": "conversation_missing"}],
}


class ArchiveServer:
    """The archive routes, as the server answers them, for whichever page is under test."""

    def __init__(self, state=EMPTY):
        self.state = copy.deepcopy(state)
        self.after = {"request": {**EMPTY, "request": REQUEST}, "retry": standing("archiving", "queued"),
                      "stop": EMPTY, "accept-gaps": standing("archived", **GAPS, gaps_accepted_by={"display_name": "Adam Admin"})}
        self.calls = []
        self.refusal = None

    def answer(self, route):
        path = urlsplit(route.request.url).path
        if not re.search(r"/groups/[^/]+/archive(/|$)", path):
            return False
        method = route.request.method
        self.calls.append((method, path, route.request.post_data_json if method == "POST" else None))
        if method == "POST" and self.refusal:
            status, message = self.refusal
            route.fulfill(status=status, json={"error": message})
            return True
        if method == "POST":
            self.state = copy.deepcopy(self.after[path.rsplit("/", 1)[-1]])
        route.fulfill(json=self.state)
        return True

    def changes(self):
        return [call for call in self.calls if call[0] == "POST"]


def group_page(page, server, features=FEATURES):
    class ArchiveFixture(GroupSettingsFixture):
        def _bootstrap(self):
            payload = super()._bootstrap()
            payload["features"].update(features)
            return payload

        def _route(self, route):
            if not server.answer(route):
                super()._route(route)

    return ArchiveFixture(page)


def panel(page):
    return page.get_by_test_id("group-archive-panel")


def badge(page, text):
    return expect(panel(page).get_by_text(text, exact=True).first).to_be_visible()


def shot(page, name):
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    panel(page).screenshot(path=str(SCREENSHOTS / f"{name}.png"))


@pytest.mark.parametrize("theme, width, height", [("light", 1440, 900), ("dark", 390, 844)])
def test_an_owner_asks_and_a_different_person_has_to_approve(page, theme, width, height):
    server = ArchiveServer()
    ui = group_page(page, server)
    ui.open("/groups/group-a/settings", theme=theme, width=width, height=height)
    badge(page, "Not archived")
    panel(page).get_by_role("button", name="Ask to archive this group").click()
    dialog = page.get_by_role("dialog", name="Ask to archive this group?")
    expect(dialog.get_by_role("note")).to_contain_text("placed on legal hold when it is approved")
    expect(dialog.get_by_role("button", name="Send request")).to_be_disabled()
    dialog.get_by_label("Reason (required)").fill(f"  {REASON} ")
    dialog.get_by_label("Case number (optional)").fill("OIG-2026-7")
    dialog.get_by_role("button", name="Send request").click()
    expect(dialog).to_have_count(0)
    badge(page, "Waiting for approval")
    expect(panel(page).get_by_text(REASON)).to_be_visible()
    expect(panel(page).get_by_role("link", name="Open the request")).to_have_attribute(
        "href", re.compile(r"/approvals/all/request-1\?group_id=group-a$"))
    # Asking is all one person can do.
    expect(panel(page).get_by_role("button")).to_have_count(0)
    assert server.changes() == [
        ("POST", "/api/groups/group-a/archive/request", {"reason": REASON, "case_number": "OIG-2026-7"})]
    shot(page, f"waiting-{theme}-{width}")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


@pytest.mark.parametrize("status, changes", [
    ("failed", {}), ("running", {"stalled": True, "cancel_requested": True}), ("queued", {"stalled": True}),
])
def test_a_package_that_stopped_can_be_retried_or_stopped(page, status, changes):
    server = ArchiveServer(standing("archiving", status, **changes))
    ui = group_page(page, server)
    ui.open("/groups/group-a/settings")
    badge(page, "Not finished")
    expect(panel(page).get_by_text("The group stays read-only so a retry can carry on")).to_be_visible()
    expect(panel(page).get_by_role("button", name="Stop the archive")).to_be_visible()
    shot(page, "failed")
    panel(page).get_by_role("button", name="Retry").click()
    badge(page, "Being archived")
    expect(panel(page).get_by_role("progressbar", name="Package progress")).to_have_attribute("aria-valuenow", "42")
    expect(panel(page).get_by_role("button", name="Retry")).to_have_count(0)
    shot(page, "building")
    panel(page).get_by_role("button", name="Stop the archive").click()
    dialog = page.get_by_role("dialog", name="Stop this archive?")
    expect(dialog).to_contain_text("releasing it needs its own request and a second person")
    dialog.get_by_role("button", name="Stop the archive").click()
    badge(page, "Not archived")
    assert [(path.rsplit("/", 1)[-1], body) for _, path, body in server.changes()] == [
        ("retry", {"archive_id": "archive-1"}), ("stop", {"archive_id": "archive-1"})]


@pytest.mark.parametrize("can_accept", [True, False])
def test_gaps_are_listed_and_accepted_by_someone_else(page, can_accept):
    server = ArchiveServer(standing("gaps", "completed_with_warnings", **GAPS, can_accept_gaps=can_accept))
    ui = group_page(page, server)
    ui.open("/groups/group-a/settings")
    badge(page, "Gaps to accept")
    expect(panel(page).get_by_text("The file could not be found.")).to_be_visible()
    expect(panel(page).get_by_text("conversation-3")).to_be_visible()
    accept = panel(page).get_by_role("button", name="Accept the gaps")
    if not can_accept:
        expect(accept).to_have_count(0)
        expect(panel(page).get_by_text("someone else has to accept")).to_be_visible()
        return
    shot(page, "gaps")
    accept.click()
    page.get_by_role("dialog", name="Accept these gaps?").get_by_role("button", name="Accept and archive").click()
    badge(page, "Archived")
    expect(panel(page).get_by_text("Gaps accepted by Adam Admin")).to_be_visible()
    expect(panel(page).get_by_text(HASH)).to_be_visible()
    expect(panel(page).get_by_role("button")).to_have_count(0)
    assert server.changes() == [("POST", "/api/groups/group-a/archive/accept-gaps", {"archive_id": "archive-1"})]


def test_an_archive_someone_else_changed_first_is_read_again(page):
    server = ArchiveServer(standing("archiving", "failed"))
    ui = group_page(page, server)
    ui.open("/groups/group-a/settings")
    badge(page, "Not finished")
    server.refusal, server.state = (409, "This archive was stopped or has finished."), copy.deepcopy(EMPTY)
    panel(page).get_by_role("button", name="Retry").click()
    badge(page, "Not archived")
    expect(page.get_by_text("This archive was stopped or has finished.")).to_be_visible()


@pytest.mark.parametrize("role, features", [
    ("Owner", {**FEATURES, "enable_workspace_archive": False}),
    ("Owner", {**FEATURES, "enable_workspace_conversation_usage_index": False}),
    ("DocumentManager", FEATURES),
])
def test_the_panel_is_absent_where_it_cannot_be_used(page, role, features):
    server = ArchiveServer()
    ui = group_page(page, server, features)
    ui.configure(role=role)
    ui.open("/groups/group-a/settings")
    if role == "Owner":
        expect(page.get_by_test_id("group-settings-section")).to_be_visible()
    else:
        # Settings, and the archive with it, is not a page a Document Manager can open.
        expect(page.get_by_text("Role: Document manager")).to_be_visible()
    expect(panel(page)).to_have_count(0)
    assert not server.calls


@pytest.mark.parametrize("enabled", [True, False])
def test_control_center_uses_the_administrator_route(page, enabled):
    server = ArchiveServer(standing("archived", location={"container": "simplechat-workspace-archives", "folder": "group-1/archive-1/"}))

    class ControlCenterFixture(GroupsFixture):
        def _route(self, route):
            if urlsplit(route.request.url).path == "/api/v2/bootstrap":
                answer = {}
                super()._route(SimpleNamespace(request=route.request, fulfill=answer.update))
                answer["json"]["features"].update(FEATURES if enabled else {})
                route.fulfill(**answer)
            elif not server.answer(route):
                super()._route(route)

    ui = ControlCenterFixture(page)
    ui.open()
    ui.drawer()
    tab = page.get_by_role("tab", name="Archive")
    if not enabled:
        expect(page.get_by_role("tab", name="Activity")).to_be_visible()
        expect(tab).to_have_count(0)
        return
    tab.click()
    badge(page, "Archived")
    expect(panel(page).get_by_text("simplechat-workspace-archives/group-1/archive-1/")).to_be_visible()
    expect(panel(page).get_by_text("set its status to active in the Status tab")).to_be_visible()
    shot(page, "archived-control-center")
    assert {path for _, path, _ in server.calls} == {"/api/v2/control-center/groups/group-1/archive"}


def test_an_approver_sees_the_case_number_and_the_legal_hold(page):
    request = {
        "id": "request-1", "group_id": "group-1", "group_name": "Finance", "request_type": "archive_workspace",
        "status": "pending", "requester_name": "Olive Owner", "requester_email": "olive@example.test", "reason": REASON,
        "created_at": "2026-12-02T12:00:00+00:00", "can_approve": True, "can_deny": True,
        "metadata": {"archive_id": "archive-1", "case_number": "OIG-2026-7", "legal_hold": "turned_off"},
    }

    class ArchiveApprovalFixture(ApprovalsDashboardFixture):
        def _route(self, route):
            if urlsplit(route.request.url).path == "/api/approvals/request-1":
                route.fulfill(json=request)
            else:
                super()._route(route)

    ui = ArchiveApprovalFixture(page, ["User"])
    ui.approvals = [request]
    ui.open("/v2/approvals/all/request-1?group_id=group-1")
    expect(page.get_by_text("OIG-2026-7")).to_be_visible()
    expect(page.get_by_text("Legal hold is turned off, so no hold is placed.")).to_be_visible()
    expect(page.get_by_text("The group becomes read-only, and everything it holds is copied")).to_be_visible()
    expect(page.get_by_text("later conversations about its documents are still recorded")).to_be_visible()
    expect(page.get_by_text("Archive Group").first).to_be_visible()
    expect(page.get_by_test_id("v2-approval-approve")).to_be_visible()
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SCREENSHOTS / "approval.png"))
