# test_v2_workspace_archive.py
"""
Browser test for the group archive screens.
Version: 1.0.467
Implemented in: 1.0.441

This test ensures that a group's Owner can ask for an archive and see it through each step, that a
failed package can be retried or stopped, that every reason for a gap has to be ticked before someone
who may accept them can, that members read that the group is archived and since when, that the panel is absent for people and deployments that can't use it, that Control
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
        "case_number": "OIG-2026-7", "gap_count": 0, "gaps": [], "gap_reasons": [], "item_counts": {}, "file_count": 128,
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
    "gap_count": 122,
    "gap_reasons": [{"kind": "documents", "reason": "original_missing", "count": 121},
                    {"kind": "conversations", "reason": "conversation_missing", "count": 1}],
    "gaps": [{"kind": "documents", "id": "doc-17", "reason": "original_missing", "file_name": "Pier <b>survey</b>.docx", "version": 2},
             {"kind": "conversations", "id": "conversation-3", "reason": "conversation_missing"}],
    "item_counts": {"documents": {"written": 270, "gap": 121}, "conversations": {"written": 8, "gap": 1}},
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


def gap_review(page):
    return page.get_by_test_id("group-archive-gaps")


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
    expect(dialog.get_by_role("note")).to_contain_text("they are not in the package")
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
    expect(panel(page).get_by_text("A legal hold placed for the archive stays")).to_be_visible()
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


@pytest.mark.parametrize("theme, width, height", [("light", 1440, 900), ("dark", 390, 844)])
def test_every_reason_is_read_before_the_gaps_are_accepted(page, theme, width, height):
    server = ArchiveServer(standing("gaps", "completed_with_warnings", **GAPS, can_accept_gaps=True))
    ui = group_page(page, server)
    ui.open("/groups/group-a/settings", theme=theme, width=width, height=height)
    badge(page, "Gaps to accept")
    name = page.get_by_test_id("group-settings-name")
    name.fill("A name that is not saved yet")
    panel(page).get_by_role("button", name="Read and accept the gaps").click()
    review = gap_review(page)
    expect(review.get_by_role("heading", name="Read what is missing from the package")).to_be_focused()
    expect(name).to_be_hidden()
    expect(review.get_by_text("122 of 400 items are missing")).to_be_visible()
    expect(review.get_by_text("Pier <b>survey</b>.docx, version 2")).to_be_visible()
    expect(review.get_by_text("And 120 more. The package lists them all.")).to_be_visible()
    expect(review.get_by_text("Conversation conversation-3")).to_be_visible()
    accept = review.get_by_role("button", name="Accept and archive")
    expect(accept).to_be_disabled()
    review.get_by_role("checkbox", name="121 files could not be found").check()
    expect(review.get_by_text("1 of 2 reasons read")).to_be_visible()
    expect(accept).to_be_disabled()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.screenshot(path=str(SCREENSHOTS / f"gaps-{theme}-{width}.png"))
    # Going back keeps what was typed in Settings, and the reasons have to be read again.
    review.get_by_role("button", name="Settings").click()
    expect(name).to_have_value("A name that is not saved yet")
    panel(page).get_by_role("button", name="Read and accept the gaps").click()
    expect(review.get_by_text("0 of 2 reasons read")).to_be_visible()
    for reason in ("121 files could not be found", "1 conversation could not be found"):
        review.get_by_role("checkbox", name=reason).check()
    server.refusal = (403, "You can no longer archive this group.")
    accept.click()
    expect(review.get_by_role("alert")).to_have_text("You can no longer archive this group.")
    server.refusal = None
    accept.click()
    badge(page, "Archived")
    expect(name).to_be_visible()
    expect(panel(page).get_by_text("Gaps accepted by Adam Admin")).to_be_visible()
    expect(panel(page).get_by_text(HASH)).to_be_visible()
    # What was accepted can still be read, and nothing can be changed.
    panel(page).get_by_role("button", name="Read what is missing").click()
    expect(review.get_by_text("121 files could not be found")).to_be_visible()
    expect(review.get_by_role("checkbox")).to_have_count(0)
    expect(review.get_by_role("button")).to_have_count(1)
    assert server.changes()[1:] == [("POST", "/api/groups/group-a/archive/accept-gaps", {"archive_id": "archive-1"})]


@pytest.mark.parametrize("enabled", [True, False])
def test_follow_ups_are_named_where_a_group_can_have_them(page, enabled):
    gaps = {
        "gap_count": 1, "gap_reasons": [{"kind": "follow_ups", "reason": "changed_while_archiving", "count": 1}],
        "gaps": [{"kind": "follow_ups", "id": "group-a", "reason": "changed_while_archiving"}],
    }
    ui = group_page(page, ArchiveServer(standing("gaps", "completed_with_warnings", **gaps)),
                    {**FEATURES, "enable_workspace_follow_ups": enabled})
    ui.open("/groups/group-a/settings")
    listed = "prompts, agent memory, follow-ups and the conversations" if enabled else "prompts, agent memory and the conversations"
    expect(panel(page).get_by_text(listed)).to_be_visible()
    # Records from before the section was turned off are still in the package, so a gap is named either way.
    panel(page).get_by_role("button", name="Read what is missing").click()
    expect(gap_review(page).get_by_text("Follow-ups", exact=True)).to_be_visible()


def test_the_person_who_asked_reads_the_gaps_but_cannot_accept_them(page):
    server = ArchiveServer(standing("gaps", "completed_with_warnings", **GAPS))
    ui = group_page(page, server)
    ui.open("/groups/group-a/settings")
    expect(panel(page).get_by_text("someone else has to accept")).to_be_visible()
    panel(page).get_by_role("button", name="Read what is missing").click()
    review = gap_review(page)
    expect(review.get_by_text("someone else has to accept")).to_be_visible()
    expect(review.get_by_role("checkbox")).to_have_count(0)
    expect(review.get_by_role("button", name="Accept and archive")).to_have_count(0)
    review.get_by_role("button", name="Stop the archive").click()
    page.get_by_role("dialog", name="Stop this archive?").get_by_role("button", name="Stop the archive").click()
    badge(page, "Not archived")
    expect(review).to_have_count(0)
    expect(page.get_by_test_id("group-settings-name")).to_be_visible()


@pytest.mark.parametrize("status, downloads, text", [
    ("locked", True, "You can read and download its documents and use them in chat. Nothing can be added, changed or "
                     "deleted. New conversations are not part of the archive."),
    ("locked", False, "You can read its documents and use them in chat."),
    ("inactive", True, "Nothing can be added, changed or deleted."),
])
def test_members_read_that_the_group_is_archived_and_since_when(page, status, downloads, text):
    ui = group_page(page, ArchiveServer())
    context = ui.configure(role="DocumentManager" if downloads else "User", status=status, downloads_admin=downloads)
    context["archived_at"] = "2026-12-14T12:00:00+00:00"
    ui.open("/groups/group-a/documents")
    line = page.get_by_test_id("group-archived-line")
    expect(line).to_contain_text("Archived on December 14, 2026.")
    expect(line).to_contain_text(text)
    # Locked is what being archived means, so it isn't said twice. Any other status still shows.
    expect(page.get_by_text("Status: Locked")).to_have_count(0)
    expect(page.get_by_text("Status: Inactive")).to_have_count(0 if status == "locked" else 1)
    expect(line.get_by_text("You can")).to_have_count(1 if status == "locked" else 0)
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SCREENSHOTS / f"member-{status}-{downloads}.png"))
    # A group that is not archived says nothing.
    context["archived_at"] = None
    page.reload()
    expect(page.get_by_text("Role: ")).to_be_visible()
    expect(line).to_have_count(0)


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
    server = ArchiveServer(standing("gaps", "completed_with_warnings", **GAPS, can_accept_gaps=True, location={
        "container": "simplechat-workspace-archives", "folder": "group-1/archive-1/"}))
    server.after["accept-gaps"]["package"]["location"] = server.state["package"]["location"]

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
    badge(page, "Gaps to accept")
    panel(page).get_by_role("button", name="Read and accept the gaps").click()
    review = gap_review(page)
    expect(review.get_by_role("button", name="Accept and archive")).to_be_disabled()
    review.screenshot(path=str(SCREENSHOTS / "gaps-control-center.png"))
    review.get_by_role("button", name="Archive", exact=True).click()
    panel(page).get_by_role("button", name="Read and accept the gaps").click()
    for box in review.get_by_role("checkbox").all():
        box.check()
    review.get_by_role("button", name="Accept and archive").click()
    badge(page, "Archived")
    expect(panel(page).get_by_text("simplechat-workspace-archives/group-1/archive-1/")).to_be_visible()
    expect(panel(page).get_by_text("set its status to active in the Status tab")).to_be_visible()
    shot(page, "archived-control-center")
    route = "/api/v2/control-center/groups/group-1/archive"
    assert {path for _, path, _ in server.calls} == {route, f"{route}/accept-gaps"}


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
