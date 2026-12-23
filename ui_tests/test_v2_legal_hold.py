# test_v2_legal_hold.py
"""
Browser test for the legal hold screens.
Version: 1.0.384
Implemented in: 1.0.384

This test ensures that a group's Owner can place a hold and ask for its release, that the panel is
absent for people and deployments that can't use it, that Control Center uses the administrator
route, that a hold someone else changed first is read again, that a refused delete of a kept
document or prompt says why and offers asking a second person, and that an approver sees which item
a request is for. It uses the built local bundle with intercepted APIs.
"""

import copy
import re
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect

from ui_tests.fixtures.group_document_management import GroupDocumentManagementFixture
from ui_tests.fixtures.group_prompts import GroupPromptsFixture
from ui_tests.fixtures.group_settings import GroupSettingsFixture
from ui_tests.fixtures.v2_documents_ready import documents_ready_bootstrap  # noqa: F401
from ui_tests.test_v2_approvals_dashboard import ApprovalsDashboardFixture
from ui_tests.test_v2_control_center_groups import GroupsFixture
from ui_tests.test_v2_group_document_management import command, open_documents, select_documents
from ui_tests.test_v2_group_prompts import details, open_prompts, row


pytestmark = [pytest.mark.ui, pytest.mark.usefixtures("documents_ready_bootstrap")]

SCREENSHOTS = Path(__file__).resolve().parents[1] / "artifacts" / "legal_hold"
KEPT = "Your organization is keeping this, so it can't be deleted."
REASON = "Subpoena 14 <img src=x onerror=alert(1)>"
FEATURES = {"enable_legal_hold": True, "enable_workspace_conversation_usage_index": True}
HOLD = {
    "active": True, "reason": REASON, "case_number": "OIG-2026-7", "placed_at": "2026-12-01T10:00:00+00:00",
    "placed_by": {"user_id": "owner", "email": "olive@example.test", "display_name": "Olive Owner"},
}


class HoldServer:
    """The hold routes, as the server answers them, for whichever page is under test."""

    def __init__(self, hold=None, read=True):
        self.state = {"hold": copy.deepcopy(hold), "release_request": None, "past_conversations_read": read}
        self.calls = []
        self.refusal = None

    def answer(self, route):
        path = urlsplit(route.request.url).path
        if "/legal-hold" not in path:
            return False
        method = route.request.method
        body = route.request.post_data_json if method == "POST" else None
        self.calls.append((method, path, body))
        if method == "POST" and self.refusal:
            status, message = self.refusal
            route.fulfill(status=status, json={"error": message})
        elif path.endswith("/item-delete-request"):
            route.fulfill(status=201, json={"delete_request": {"id": "request-9", **body}})
        elif path.endswith("/release-request"):
            self.state["release_request"] = {
                "id": "request-1", "reason": body["reason"], "requested_by": "Olive Owner",
                "created_at": "2026-12-02T10:00:00+00:00", "expires_at": "2026-12-05T10:00:00+00:00",
            }
            route.fulfill(status=201, json=self.state)
        elif method == "POST":
            self.state["hold"] = {**HOLD, "reason": body["reason"], "case_number": body["case_number"]}
            route.fulfill(status=201, json=self.state)
        else:
            route.fulfill(json=self.state)
        return True


def with_hold(base, features=FEATURES):
    """A page fixture with legal hold turned on and its routes served."""

    class HoldFixture(base):
        def __init__(self, page, server):
            self.server = server
            super().__init__(page)

        def _bootstrap(self):
            payload = super()._bootstrap()
            payload["features"].update(features)
            return payload

        def _route(self, route):
            if not self.server.answer(route):
                super()._route(route)

    return HoldFixture


def panel(page):
    return page.get_by_test_id("legal-hold-panel")


@pytest.mark.parametrize("theme, width, height", [("light", 1440, 900), ("dark", 390, 844)])
def test_an_owner_places_a_hold_and_asks_for_its_release(page, theme, width, height):
    server = HoldServer(read=False)
    ui = with_hold(GroupSettingsFixture)(page, server)
    ui.open("/groups/group-a/settings", theme=theme, width=width, height=height)
    expect(panel(page).get_by_text("Not on hold")).to_be_visible()
    expect(panel(page).get_by_role("note")).to_contain_text("haven't all been read")

    panel(page).get_by_role("button", name="Place on legal hold").click()
    dialog = page.get_by_role("dialog", name="Place this group on legal hold?")
    expect(dialog.get_by_role("button", name="Place hold")).to_be_disabled()
    dialog.get_by_label("Reason (required)").fill(f"  {REASON} ")
    dialog.get_by_label("Case number (optional)").fill("OIG-2026-7")
    dialog.get_by_role("button", name="Place hold").click()
    expect(dialog).to_have_count(0)
    expect(panel(page).get_by_text("On hold", exact=True)).to_be_visible()
    expect(panel(page).get_by_text(REASON)).to_be_visible()
    assert server.calls[-1] == (
        "POST", "/api/groups/group-a/legal-hold", {"reason": REASON, "case_number": "OIG-2026-7"})

    panel(page).get_by_role("button", name="Ask to release the hold").click()
    dialog = page.get_by_role("dialog", name="Ask to release this hold?")
    dialog.get_by_label("Reason (required)").fill("Case closed")
    dialog.get_by_role("button", name="Send request").click()
    expect(panel(page).get_by_text("Release requested by Olive Owner")).to_be_visible()
    expect(panel(page).get_by_role("link", name="Open the request")).to_have_attribute(
        "href", re.compile(r"/approvals/all/request-1\?group_id=group-a$"))
    expect(panel(page).get_by_text("On hold", exact=True)).to_be_visible()
    expect(panel(page).get_by_role("button", name="Ask to release the hold")).to_have_count(0)
    assert server.calls[-1][1:] == ("/api/groups/group-a/legal-hold/release-request", {"reason": "Case closed"})
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    panel(page).screenshot(path=str(SCREENSHOTS / f"group-{theme}-{width}.png"))
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_a_hold_someone_else_placed_first_is_read_again(page):
    server = HoldServer()
    ui = with_hold(GroupSettingsFixture)(page, server)
    ui.open("/groups/group-a/settings")
    panel(page).get_by_role("button", name="Place on legal hold").click()
    server.refusal = (409, "This group is already on legal hold.")
    server.state["hold"] = copy.deepcopy(HOLD)
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Reason (required)").fill("Second matter")
    dialog.get_by_role("button", name="Place hold").click()
    expect(dialog).to_have_count(0)
    expect(panel(page).get_by_text("On hold", exact=True)).to_be_visible()
    expect(panel(page).get_by_text(REASON)).to_be_visible()


@pytest.mark.parametrize("role, features", [
    ("Owner", {**FEATURES, "enable_legal_hold": False}),
    ("Owner", {**FEATURES, "enable_workspace_conversation_usage_index": False}),
    ("DocumentManager", FEATURES),
])
def test_the_panel_is_absent_where_hold_cannot_be_used(page, role, features):
    server = HoldServer(hold=HOLD)
    ui = with_hold(GroupSettingsFixture, features)(page, server)
    ui.configure(role=role)
    ui.open("/groups/group-a/settings")
    if role == "Owner":
        expect(page.get_by_test_id("group-settings-section")).to_be_visible()
    else:
        # Settings, and the hold with it, is not a page a Document Manager can open.
        expect(page.get_by_text("Role: Document manager")).to_be_visible()
    expect(panel(page)).to_have_count(0)
    assert not server.calls


@pytest.mark.parametrize("enabled", [True, False])
def test_control_center_uses_the_administrator_route(page, enabled):
    server = HoldServer(hold=HOLD)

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
    tab = page.get_by_role("tab", name="Legal hold")
    if not enabled:
        expect(page.get_by_role("tab", name="Activity")).to_be_visible()
        expect(tab).to_have_count(0)
        return
    tab.click()
    expect(panel(page).get_by_text("OIG-2026-7")).to_be_visible()
    panel(page).get_by_role("button", name="Ask to release the hold").click()
    dialog = page.get_by_role("dialog", name="Ask to release this hold?")
    dialog.get_by_label("Reason (required)").fill("Case closed")
    dialog.get_by_role("button", name="Send request").click()
    expect(panel(page).get_by_text("Release requested by Olive Owner")).to_be_visible()
    assert {path for _, path, _ in server.calls} == {
        "/api/v2/control-center/groups/group-1/legal-hold",
        "/api/v2/control-center/groups/group-1/legal-hold/release-request",
    }


@pytest.mark.parametrize("role", ["Owner", "DocumentManager"])
def test_a_kept_document_offers_asking_a_second_person(page, role):
    server = HoldServer(hold=HOLD)
    ui = with_hold(GroupDocumentManagementFixture)(page, server)
    ui.set_policy(role=role)
    open_documents(ui)
    select_documents(ui, "same-document")
    command(ui, "Delete").click()
    # The body group_operation_error builds for a kept document.
    ui.queue_operation("DELETE", "same-document", query={"delete_mode": ["all_versions"]},
                       response={"error": "item_retained", "message": KEPT}, status=409)
    page.get_by_role("dialog", name="Delete documents").get_by_role("button", name="Delete", exact=True).click()
    dialog = page.get_by_role("dialog", name="These documents are being kept")
    expect(dialog.get_by_text(KEPT)).to_be_visible()
    expect(dialog.get_by_role("button", name="Retry delete")).to_have_count(0)
    ask = dialog.get_by_role("button", name="Ask to delete this document")
    if role != "Owner":
        expect(ask).to_have_count(0)
        assert not server.calls
        return
    ask.click()
    expect(dialog.get_by_text("every version of the document")).to_be_visible()
    dialog.get_by_label("Reason (required)").fill("Uploaded by mistake")
    dialog.get_by_role("button", name="Send request").click()
    expect(dialog.get_by_text("Request sent.")).to_be_visible()
    assert server.calls == [("POST", "/api/groups/group-a/legal-hold/item-delete-request", {
        "item_type": "document", "item_id": "same-document", "reason": "Uploaded by mistake"})]
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SCREENSHOTS / "document-asked.png"))


def test_a_kept_prompt_says_why_and_can_be_asked_for(page):
    server = HoldServer(hold=HOLD)

    class KeptPromptFixture(with_hold(GroupPromptsFixture)):
        def _route(self, route):
            if route.request.method == "DELETE" and "/prompts/" in route.request.url:
                # The body the scoped prompt routes build for a kept prompt.
                route.fulfill(status=409, json={"error": KEPT, "error_code": "item_retained"})
            else:
                super()._route(route)

    ui = KeptPromptFixture(page, server)
    open_prompts(ui)
    row(ui, "Weekly status").click()
    details(ui).get_by_role("button", name="Delete", exact=True).click()
    details(ui).get_by_role("button", name="Delete", exact=True).click()
    alert = page.get_by_role("alert").filter(has_text=KEPT)
    expect(alert).to_be_visible()
    alert.get_by_role("button", name="Ask to delete this prompt").click()
    alert.get_by_label("Reason (required)").fill("Duplicate")
    server.refusal = (409, "Someone already asked to delete this item.")
    alert.get_by_role("button", name="Send request").click()
    expect(page.get_by_text("Someone already asked to delete this item.")).to_be_visible()
    server.refusal = None
    page.get_by_role("button", name="Send request").click()
    expect(page.get_by_text("Request sent.")).to_be_visible()
    assert server.calls[-1] == ("POST", "/api/groups/group-a/legal-hold/item-delete-request", {
        "item_type": "prompt", "item_id": "weekly-status", "reason": "Duplicate"})


def test_an_approver_sees_which_item_the_request_is_for(page):
    request = {
        "id": "request-9", "group_id": "group-1", "group_name": "Finance", "request_type": "delete_held_item",
        "status": "pending", "requester_name": "Olive Owner", "requester_email": "olive@example.test",
        "reason": "Uploaded by mistake", "created_at": "2026-12-02T12:00:00+00:00", "can_approve": True,
        "can_deny": True, "metadata": {"item_type": "document", "item_title": "ledger <b>2026</b>.pdf"},
    }

    class HeldApprovalFixture(ApprovalsDashboardFixture):
        def _route(self, route):
            if urlsplit(route.request.url).path == "/api/approvals/request-9":
                route.fulfill(json=request)
            else:
                super()._route(route)

    ui = HeldApprovalFixture(page, ["User"])
    ui.approvals = [request]
    ui.open("/v2/approvals/all/request-9?group_id=group-1")
    expect(page.get_by_text("ledger <b>2026</b>.pdf")).to_be_visible()
    expect(page.get_by_text("Delete an Item on Legal Hold").first).to_be_visible()
    expect(page.get_by_test_id("v2-approval-approve")).to_be_visible()
