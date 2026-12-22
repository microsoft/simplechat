# test_v2_conversation_access_requests.py
"""
Browser test for asking to read a group's conversations, approving it and ending the access.
Version: 1.0.366
Implemented in: 1.0.366

This test ensures that conversations are chosen in the group's list and asked for with a reason, that
the request says what it covers, that waiting requests and access are listed with a way to end access,
that the Approvals page shows what is asked and lets the approver decide whether people are told, that
a refused approval shows what the request says now, and that nothing is offered while the setting is
off. It uses the built local bundle with intercepted APIs.
"""

import copy
import re
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect

from ui_tests.fixtures.v2_documents_ready import documents_ready_bootstrap  # noqa: F401
from ui_tests.test_v2_approvals_and_terms_pages import ApprovalsFixture
from ui_tests.test_v2_conversation_access_viewer import BASE, ENDS, SCREENSHOTS, AccessFixture, open_list
from ui_tests.test_v2_conversation_usage import usage_row

pytestmark = [pytest.mark.ui, pytest.mark.usefixtures("documents_ready_bootstrap")]

OLGA = {"user_id": "olga", "display_name": "Olga Owner", "email": "olga@example.test"}
ADA = {"user_id": "ada", "display_name": "Ada Admin", "email": "ada@example.test"}


def grant(**values):
    return {
        "id": "approval:a1", "status": "active", "grantee": OLGA, "approved_by": ADA, "justification": "Payment dispute",
        "case_number": "24-1", "granted_at": "2026-12-20T10:00:00+00:00", "expires_at": ENDS, "ended_at": None,
        "ended_by": None, "owner_notified": True, "can_end": True,
        "coverage": {"mode": "conversations", "conversation_ids": ["conversation-1", "conversation-2"], "as_of": None}, **values,
    }


class RequestFixture(AccessFixture):
    """The group's list with an in-memory record of requests and access."""

    def __init__(self, page):
        self.posts = []
        self.refusal = None
        self.overview = {"options": {"days": [7, 30], "max_conversations": 200}, "requests": [], "grants": []}
        super().__init__(page)
        self.grants = []
        self.rows.append(usage_row(3, conversation_title="Old notes", conversation_state="deleted"))

    def _route(self, route):
        path = urlsplit(route.request.url).path
        if path == BASE:
            route.fulfill(json=self.overview)
        elif path.startswith(BASE) and route.request.method == "POST":
            self.posts.append((path.removeprefix(BASE), route.request.post_data_json))
            if self.refusal:
                route.fulfill(status=self.refusal[0], json={"error": self.refusal[1]})
                return
            if path.endswith("/end"):
                self.overview["grants"][0].update(status="revoked", can_end=False, ended_at=ENDS, ended_by="Olga Owner")
            else:
                body = self.posts[-1][1]
                self.overview["requests"] = [{
                    "id": "req-1", "reason": body["justification"], "requested_by": "Olga Owner", "mine": True,
                    "coverage_mode": body["coverage"]["mode"], "conversation_count": 2, "days": body["days"],
                    "case_number": body["case_number"], "created_at": ENDS, "expires_at": ENDS, "can_decide": False}]
            route.fulfill(json={})
        else:
            super()._route(route)


@pytest.fixture
def request_ui(page):
    return RequestFixture(page)


@pytest.mark.parametrize("theme, width, height", [("light", 1440, 900), ("dark", 390, 844)])
def test_conversations_are_chosen_and_asked_for(request_ui, theme, width, height):
    page = request_ui.page
    listing = open_list(request_ui, theme=theme, width=width, height=height)
    panel = listing.get_by_test_id("conversation-access-panel")
    ask = panel.get_by_role("button", name="Ask to read chosen")
    expect(ask).to_be_disabled()
    # A deleted conversation can't be read, so it can't be asked for.
    expect(listing.get_by_role("checkbox")).to_have_count(2)
    listing.get_by_role("checkbox", name="Choose Vendor payments").check()
    # The choice stays while the list is searched again.
    listing.get_by_role("button", name="Apply").click()
    listing.get_by_role("checkbox", name="Choose Holiday rota").check()
    expect(listing.get_by_role("checkbox", name="Choose Vendor payments")).to_be_checked()

    ask.click()
    dialog = page.get_by_role("dialog", name="Ask to read conversations")
    expect(dialog.get_by_text("2 conversations")).to_be_visible()
    expect(dialog.get_by_role("listitem")).to_have_text(["Vendor payments", "Holiday rota"])
    send = dialog.get_by_role("button", name="Send request")
    expect(send).to_be_disabled()
    dialog.get_by_label("Reason").fill("  Payment dispute ")
    dialog.get_by_label("Case number (optional)").fill("24-1")
    dialog.get_by_label("Access lasts").select_option("30")
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SCREENSHOTS / f"request-{theme}-{width}.png"))

    # A refusal keeps what was typed.
    request_ui.refusal = (409, "You already asked for this.")
    send.click()
    expect(dialog.get_by_role("alert")).to_contain_text("You already asked for this.")
    request_ui.refusal = None
    send.click()
    expect(dialog).to_have_count(0)
    assert request_ui.posts[-1] == ("/requests", {
        "coverage": {"mode": "conversations", "conversation_ids": ["conversation-1", "conversation-2"]},
        "justification": "Payment dispute", "case_number": "24-1", "days": 30})
    waiting = panel.get_by_role("region", name="Waiting for approval")
    expect(waiting).to_contain_text("2 conversations for 30 days")
    expect(waiting.get_by_role("link", name="Open request")).to_have_attribute(
        "href", re.compile(r"/approvals/group/req-1\?group_id=group-a$"))
    expect(listing.get_by_role("checkbox", name="Choose Vendor payments")).not_to_be_checked()
    page.screenshot(path=str(SCREENSHOTS / f"waiting-{theme}-{width}.png"))
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_everything_can_be_asked_for_and_says_what_that_means(request_ui):
    listing = open_list(request_ui)
    listing.get_by_role("button", name="Ask to read all").click()
    dialog = request_ui.page.get_by_role("dialog", name="Ask to read conversations")
    expect(dialog).to_contain_text("including ones the filters hide")
    dialog.get_by_label("Reason").fill("Audit")
    dialog.get_by_role("button", name="Send request").click()
    expect(dialog).to_have_count(0)
    assert request_ui.posts == [("/requests", {
        "coverage": {"mode": "workspace"}, "justification": "Audit", "case_number": "", "days": 7})]


def test_access_is_listed_and_can_be_ended(request_ui):
    request_ui.overview["grants"] = [grant(), grant(id="approval:a2", status="expired", can_end=False, grantee=ADA)]
    page = request_ui.page
    listing = open_list(request_ui)
    current = listing.get_by_role("region", name="Who can read now")
    expect(current.get_by_role("listitem")).to_have_count(1)
    expect(current).to_contain_text("Olga Owner")
    expect(current).to_contain_text("2 conversations. Approved by Ada Admin.")
    expect(current).to_contain_text("Case 24-1")
    page.screenshot(path=str(SCREENSHOTS / "access-light-1440.png"))
    current.get_by_role("button", name="End access for Olga Owner").click()
    dialog = page.get_by_role("dialog", name="End this access?")
    assert request_ui.posts == []
    request_ui.refusal = (503, "This could not be read or saved. Try again.")
    dialog.get_by_role("button", name="End access").click()
    expect(dialog.get_by_role("alert")).to_contain_text("could not be read or saved")
    request_ui.refusal = None
    dialog.get_by_role("button", name="End access").click()
    expect(current).to_have_count(0)
    assert request_ui.posts[-1][0] in ("/grants/approval:a1/end", "/grants/approval%3Aa1/end")
    listing.get_by_text("Access that ended (2)").click()
    expect(listing.get_by_text(re.compile("by Olga Owner"))).to_be_visible()


def test_nothing_can_be_asked_while_the_setting_is_off(request_ui):
    request_ui.access_on = False
    listing = open_list(request_ui)
    expect(listing.get_by_role("checkbox")).to_have_count(0)
    expect(listing.get_by_test_id("conversation-access-panel")).to_have_count(0)


REQUEST = {
    "id": "req-1", "group_id": "group-a", "group_name": "Finance", "request_type": "view_workspace_conversations",
    "status": "pending", "requester_id": "olga", "requester_name": "Olga Owner", "requester_email": "olga@example.test",
    "reason": "Payment dispute", "created_at": "2026-12-22T12:00:00+00:00", "expires_at": ENDS, "can_approve": True, "can_deny": True,
    "metadata": {
        "coverage": {"mode": "conversations", "conversation_ids": ["c1", "c2"]}, "days": 30, "case_number": "24-1",
        "conversation_count": 2, "conversations": [
            {"id": "c1", "title": "Vendor <b>payments</b>", "person": "Ana Analyst"}, {"id": "c2", "title": "", "person": "Sam"}]},
    "conversation_access": {"owner_notice": "approver_decides", "grant": None},
}


class DecisionFixture(ApprovalsFixture):
    """The approvals page with one request to read conversations."""

    def __init__(self, page):
        super().__init__(page)
        self.approvals = [copy.deepcopy(REQUEST)]
        self.failure = ""
        self.ended = []

    def _route(self, route):
        path, method = urlsplit(route.request.url).path, route.request.method
        item = self.approvals[0]
        if method == "POST" and "/conversation-access/grants/" in path:
            self.ended.append(path)
            item["conversation_access"]["grant"].update(status="revoked", can_end=False, ended_at=ENDS)
            route.fulfill(json={})
        elif method == "POST" and self.failure:
            item.update(status="failed", can_approve=False, can_deny=False, execution_result=self.failure)
            route.fulfill(status=409, json={"error": self.failure})
        else:
            super()._route(route)
            if method == "POST" and path.endswith("/approve"):
                item.update(status="executed", execution_result="Access was given.")
                item["conversation_access"]["grant"] = grant()


@pytest.fixture
def decision_ui(page):
    fixture = DecisionFixture(page)
    yield fixture
    fixture.assert_clean()


@pytest.mark.parametrize("notice, untick, sent", [
    ("approver_decides", False, True), ("approver_decides", True, False), ("always", False, None), ("never", False, None),
])
def test_the_approver_sees_what_is_asked_and_decides_who_is_told(decision_ui, notice, untick, sent):
    page = decision_ui.page
    decision_ui.approvals[0]["conversation_access"]["owner_notice"] = notice
    decision_ui.open("/v2/approvals/group/req-1?group_id=group-a")
    asked = page.get_by_test_id("v2-approval-conversation-access")
    expect(asked).to_contain_text("30 days from approval")
    expect(asked.get_by_role("listitem")).to_contain_text(["Vendor <b>payments</b>", "Untitled conversation"])
    expect(page.get_by_text("Read only. Not change, export or join.")).to_be_visible()
    tell = page.get_by_test_id("v2-approval-notify-owner")
    if notice == "approver_decides":
        expect(tell).to_be_checked()
        tell.set_checked(not untick)
    else:
        expect(tell).to_have_count(0)
        expect(page.get_by_text("will be told" if notice == "always" else "will not be told")).to_be_visible()
    page.screenshot(path=str(SCREENSHOTS / f"approve-{notice}.png"))
    page.get_by_test_id("v2-approval-approve").click()
    given = page.get_by_test_id("v2-approval-given-access")
    expect(given).to_contain_text("Access ends")
    _id, action, body = decision_ui.decisions[0]
    assert action == "approve" and body.get("notify_owner") is sent
    given.get_by_role("button", name="End access for Olga Owner").click()
    page.get_by_role("dialog").get_by_role("button", name="End access").click()
    expect(given).to_contain_text("Access ended")
    assert len(decision_ui.ended) == 1


def test_an_approval_that_gave_nothing_says_why(decision_ui):
    page = decision_ui.page
    decision_ui.failure = "The conversations were deleted, so there is nothing to read."
    decision_ui.open("/v2/approvals/group/req-1?group_id=group-a")
    page.get_by_test_id("v2-approval-approve").click()
    expect(page.get_by_test_id("v2-approval-result")).to_contain_text(decision_ui.failure)
    expect(page.get_by_test_id("v2-approval-decision")).to_have_count(0)
