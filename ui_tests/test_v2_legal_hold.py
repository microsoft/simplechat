# test_v2_legal_hold.py
"""
Browser test for the legal hold screens.
Version: 1.0.456
Implemented in: 1.0.422

This test ensures that a group's Owner can place a hold and ask for its release in the Legal hold
section, that its history shows every kind of request, that the section is absent for people and
deployments that can't use it, that Control Center uses the administrator route, that a hold someone
else changed first is read again, that kept documents and prompts are marked and Delete asks a second
person, that a refused delete still says why and offers the same, and that an approver sees which
item a request is for. It uses the built local bundle with intercepted APIs.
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
        self.state = {
            "hold": copy.deepcopy(hold), "release_possible": bool(hold), "release_request": None,
            "past_conversations_read": read,
        }
        self.calls = []
        self.refusal = None
        self.history = []
        self.unreadable = False

    def answer(self, route):
        path = urlsplit(route.request.url).path
        if not path.startswith("/api/") or "/legal-hold" not in path:
            return False
        method = route.request.method
        body = route.request.post_data_json if method == "POST" else None
        self.calls.append((method, path, body))
        if method == "GET" and self.unreadable:
            route.fulfill(status=500, json={"error": "The legal hold could not be read."})
        elif path.endswith("/history"):
            route.fulfill(json={"history": self.history, "older_left_out": len(self.history) > 5})
        elif method == "POST" and self.refusal:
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
            self.state["release_possible"] = True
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


def posts(server):
    return [call for call in server.calls if call[0] == "POST"]


def send_ask(page, item_type, reason):
    dialog = page.get_by_role("dialog", name=f"Ask to delete this {item_type}")
    expect(dialog.get_by_role("button", name="Send request")).to_be_disabled()
    dialog.get_by_label("Reason (required)").fill(reason)
    dialog.get_by_role("button", name="Send request").click()


@pytest.mark.parametrize("theme, width, height", [("light", 1440, 900), ("dark", 390, 844)])
def test_an_owner_places_a_hold_and_asks_for_its_release(page, theme, width, height):
    server = HoldServer(read=False)
    ui = with_hold(GroupSettingsFixture)(page, server)
    ui.open("/groups/group-a/legal-hold", theme=theme, width=width, height=height)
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
    assert posts(server)[-1] == (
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
    assert posts(server)[-1][1:] == ("/api/groups/group-a/legal-hold/release-request", {"reason": "Case closed"})
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    panel(page).screenshot(path=str(SCREENSHOTS / f"group-{theme}-{width}.png"))
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


@pytest.mark.parametrize("enabled", [True, False])
def test_what_a_hold_keeps_names_follow_ups_only_while_groups_have_them(page, enabled):
    ui = with_hold(GroupSettingsFixture, {**FEATURES, "enable_workspace_follow_ups": enabled})(page, HoldServer())
    ui.open("/groups/group-a/legal-hold")
    kept = panel(page).get_by_role("list").filter(has_text="Agent memory")
    expect(kept.get_by_role("listitem")).to_have_count(5 if enabled else 4)
    expect(kept.get_by_text("Follow-ups", exact=True)).to_have_count(1 if enabled else 0)


def test_a_hold_someone_else_placed_first_is_read_again(page):
    server = HoldServer()
    ui = with_hold(GroupSettingsFixture)(page, server)
    ui.open("/groups/group-a/legal-hold")
    panel(page).get_by_role("button", name="Place on legal hold").click()
    server.refusal = (409, "This group is already on legal hold.")
    server.state.update(hold=copy.deepcopy(HOLD), release_possible=True)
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
def test_the_section_is_absent_where_hold_cannot_be_used(page, role, features):
    server = HoldServer(hold=HOLD)
    ui = with_hold(GroupSettingsFixture, features)(page, server)
    ui.configure(role=role)
    ui.open("/groups/group-a/legal-hold")
    expect(page.get_by_text("Section not found")).to_be_visible()
    expect(page.get_by_role("link", name="Legal hold")).to_have_count(0)
    expect(panel(page)).to_have_count(0)
    assert not server.calls


def test_a_legal_workspace_says_its_hold_cannot_be_released(page):
    server = HoldServer(hold=HOLD)
    server.state["release_possible"] = False
    ui = with_hold(GroupSettingsFixture)(page, server)
    ui.open("/groups/group-a/legal-hold")
    expect(panel(page).get_by_text("its hold can't be released")).to_be_visible()
    expect(panel(page).get_by_role("button", name="Ask to release the hold")).to_have_count(0)


@pytest.mark.parametrize("role, linked", [("Owner", True), ("DocumentManager", False)])
def test_the_legal_workspace_rules_link_to_the_section_for_people_who_have_it(page, role, linked):
    ui = with_hold(GroupSettingsFixture)(page, HoldServer(hold=HOLD))
    ui.configure(role=role)["workspace"]["workspace_type"] = "legal"
    ui.open("/groups/group-a")
    meaning = page.get_by_role("group", name="What a legal workspace means")
    page.get_by_role("button", name="What this means").click()
    link = meaning.get_by_role("link", name="Open Legal hold")
    expect(meaning).to_contain_text("The hold can\u2019t be released.")
    expect(link).to_have_count(1 if linked else 0)
    if linked:
        link.click()
        expect(panel(page)).to_be_visible()
        expect(meaning).to_have_count(0)
        # Already there, so the rules don't offer it again.
        page.get_by_role("button", name="What this means").click()
        expect(meaning).to_be_visible()
        expect(link).to_have_count(0)


def test_the_section_opens_before_the_workspace_agreement_is_accepted(page):
    # The hold routes don't ask for the agreement, so the page must not either.
    ui = with_hold(GroupSettingsFixture)(page, HoldServer(hold=HOLD))
    ui.configure(role="Owner")["agreement"] = {"applies": True, "needed": True}
    ui.open("/groups/group-a/legal-hold")
    expect(panel(page).get_by_text("On hold", exact=True)).to_be_visible()


def test_the_history_shows_what_happened_to_each_request(page):
    server = HoldServer(hold=HOLD)

    def entry(number, kind, status, **fields):
        return {"id": f"r{number}", "kind": kind, "status": status, "at": f"2026-12-0{number}T10:00:00",
                "by": "Olive Owner", "decided_by": "Adam Admin", "reason": f"Reason {number}", **fields}

    item = {"item_type": "document", "item_title": "ledger <b>2026</b>.pdf"}
    server.history = [
        entry(6, "release", "waiting", decided_by="", expires_at="2026-12-09T10:00:00"),
        entry(5, "delete", "done", **item), entry(4, "delete", "denied", **item),
        entry(3, "delete", "expired", decided_by="", **item), entry(2, "release", "failed"),
        entry(1, "placed", "done", decided_by=""),
    ]
    ui = with_hold(GroupSettingsFixture)(page, server)
    ui.open("/groups/group-a/legal-hold")
    rows = page.get_by_test_id("legal-hold-history").get_by_role("listitem")
    expect(rows).to_have_count(6)
    for index, texts in enumerate([
        ("Release of the hold requested by Olive Owner", "Waiting for a different person"),
        ("Deleted \u201cledger <b>2026</b>.pdf\u201d", "Asked by Olive Owner, approved by Adam Admin"),
        ("denied", "denied by Adam Admin"), ("not approved in time", "Asked by Olive Owner"),
        ("Release of the hold approved but not carried out", "Reason 2"), ("Hold placed by Olive Owner", "Reason 1"),
    ]):
        for text in texts:
            expect(rows.nth(index)).to_contain_text(text)
    expect(rows.get_by_role("link", name="Open the request")).to_have_count(1)
    expect(page.get_by_text("Older requests aren't shown.")).to_be_visible()
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SCREENSHOTS / "history.png"), full_page=True)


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
        "/api/v2/control-center/groups/group-1/legal-hold/history",
        "/api/v2/control-center/groups/group-1/legal-hold/release-request",
    }


def test_a_kept_document_is_marked_and_delete_asks_a_second_person(page):
    server = HoldServer(hold=HOLD)
    ui = with_hold(GroupDocumentManagementFixture)(page, server)
    ui.set_policy(role="Owner")
    open_documents(ui)
    expect(page.get_by_text("Kept: legal hold").first).to_be_visible()
    select_documents(ui, "same-document")
    command(ui, "Ask to delete").click()
    send_ask(page, "document", "Uploaded by mistake")
    expect(page.get_by_role("dialog", name="Request sent").get_by_role("link", name="Open the request")).to_have_attribute(
        "href", re.compile(r"/approvals/all/request-9\?group_id=group-a$"))
    assert posts(server) == [("POST", "/api/groups/group-a/legal-hold/item-delete-request", {
        "item_type": "document", "item_id": "same-document", "reason": "Uploaded by mistake"})]
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SCREENSHOTS / "document-asked.png"))


@pytest.mark.parametrize("role", ["Owner", "DocumentManager"])
def test_a_refused_delete_says_why_when_the_hold_was_not_known(page, role):
    server = HoldServer(hold=HOLD)
    server.unreadable = True
    ui = with_hold(GroupDocumentManagementFixture)(page, server)
    ui.set_policy(role=role)
    open_documents(ui)
    select_documents(ui, "same-document")
    expect(page.get_by_text("Kept: legal hold")).to_have_count(0)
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
    send_ask(page, "document", "Uploaded by mistake")
    expect(page.get_by_role("dialog", name="Request sent")).to_be_visible()
    assert posts(server) == [("POST", "/api/groups/group-a/legal-hold/item-delete-request", {
        "item_type": "document", "item_id": "same-document", "reason": "Uploaded by mistake"})]


@pytest.mark.parametrize("known", [True, False])
def test_a_kept_prompt_can_be_asked_for(page, known):
    server = HoldServer(hold=HOLD)
    server.unreadable = not known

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
    if known:
        expect(page.get_by_text("Kept: legal hold").first).to_be_visible()
        details(ui).get_by_role("button", name="Ask to delete").click()
    else:
        details(ui).get_by_role("button", name="Delete", exact=True).click()
        details(ui).get_by_role("button", name="Delete", exact=True).click()
        page.get_by_role("alert").filter(has_text=KEPT).get_by_role("button", name="Ask to delete this prompt").click()
    server.refusal = (409, "Someone already asked to delete this item.")
    send_ask(page, "prompt", "Duplicate")
    expect(page.get_by_text("Someone already asked to delete this item.")).to_be_visible()
    server.refusal = None
    page.get_by_role("button", name="Send request").click()
    expect(page.get_by_role("dialog", name="Request sent")).to_be_visible()
    assert posts(server)[-1] == ("POST", "/api/groups/group-a/legal-hold/item-delete-request", {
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
