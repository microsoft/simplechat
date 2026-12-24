# test_v2_conversation_access_requests.py
"""
Browser test for asking to read a group's conversations, approving it and ending the access.
Version: 1.0.420
Implemented in: 1.0.420

This test ensures that each conversation in the group's list can be put in a request beside it and says
whether it waits, can be read or can't be, that the request says what it covers and keeps what was
typed, that a phone has a way from the list to the request, that waiting requests and access are listed
with a way to end access, also from an open conversation, that the approver sees what is asked and has
to choose whether people are told, with the exact notice shown, that a rule set by an administrator is
one line, that a refused approval shows what the request says now, and that nothing is offered while
the setting is off. It uses the built local bundle with intercepted APIs.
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


def waiting(**values):
    return {
        "id": "req-1", "reason": "Payment dispute", "requested_by": "Olga Owner", "mine": True, "conversation_count": 2,
        "coverage": {"mode": "conversations", "conversation_ids": ["conversation-1", "conversation-2"], "as_of": None},
        "days": 30, "case_number": "24-1", "created_at": ENDS, "expires_at": ENDS, "can_decide": False, **values,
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
                self.grants = []
                self.overview["grants"][0].update(status="revoked", can_end=False, ended_at=ENDS, ended_by="Olga Owner")
            else:
                body = self.posts[-1][1]
                self.overview["requests"] = [waiting(
                    reason=body["justification"], days=body["days"], case_number=body["case_number"],
                    coverage={"conversation_ids": [], "as_of": ENDS, **body["coverage"]})]
            route.fulfill(json={})
        else:
            super()._route(route)


@pytest.fixture
def request_ui(page):
    return RequestFixture(page)


def row(listing, title):
    return listing.get_by_role("listitem").filter(has=listing.page.get_by_role("heading", name=title))


@pytest.mark.parametrize("theme, width, height", [("light", 1440, 900), ("light", 1024, 768), ("dark", 390, 844)])
def test_conversations_are_chosen_and_asked_for(request_ui, theme, width, height):
    page = request_ui.page
    listing = open_list(request_ui, theme=theme, width=width, height=height)
    request = listing.get_by_role("region", name="Your request")
    expect(request.get_by_label("Reason")).to_have_count(0)
    first = listing.get_by_role("button", name="Ask to read Vendor payments")
    second = listing.get_by_role("button", name="Ask to read Holiday rota")
    # A deleted conversation can't be read, so it can't be asked for.
    expect(row(listing, "Old notes")).to_contain_text("Deleted conversations can't be opened")
    expect(listing.get_by_role("button", name=re.compile("^Ask to read "))).to_have_count(2)
    first.click()
    expect(first).to_have_attribute("aria-pressed", "true")
    expect(first).to_have_text("In your request")
    # The choice stays while the list is searched again, and can be taken back in both places.
    listing.get_by_role("button", name="Apply").click()
    second.click()
    chosen = request.get_by_role("list", name="Conversations in your request")
    expect(chosen.get_by_role("listitem")).to_have_text(["Vendor payments", "Holiday rota"])
    first.click()
    expect(chosen.get_by_role("listitem")).to_have_text(["Holiday rota"])
    request.get_by_role("button", name="Remove Holiday rota").click()
    expect(second).to_have_attribute("aria-pressed", "false")
    first.click()
    second.click()

    jump = listing.get_by_role("button", name="Finish your request (2)")
    if width == 1440:
        expect(jump).to_be_hidden()
        assert request.bounding_box()["x"] > row(listing, "Vendor payments").bounding_box()["x"] + 400
    else:
        expect(jump).to_be_in_viewport()
        jump.click()
        expect(request.get_by_role("heading", name="Your request")).to_be_focused()
        expect(request.get_by_role("heading", name="Your request")).to_be_in_viewport()

    send = request.get_by_role("button", name="Ask to read 2")
    expect(send).to_be_disabled()
    request.get_by_label("Reason").fill("  Payment dispute ")
    request.get_by_label("Case number (optional)").fill("24-1")
    request.get_by_text("30 days").click()
    expect(request.get_by_role("radio", name="30 days")).to_be_checked()
    # Choosing must not move the page away from the form.
    expect(request.get_by_text("30 days")).to_be_in_viewport()
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SCREENSHOTS / f"request-{theme}-{width}.png"))

    # A refusal keeps what was typed.
    request_ui.refusal = (409, "You already asked for this.")
    send.click()
    expect(request.get_by_role("alert")).to_contain_text("You already asked for this.")
    expect(request.get_by_label("Reason")).to_have_value("  Payment dispute ")
    request_ui.refusal = None
    send.click()
    expect(request.get_by_label("Reason")).to_have_count(0)
    assert request_ui.posts[-1] == ("/requests", {
        "coverage": {"mode": "conversations", "conversation_ids": ["conversation-1", "conversation-2"]},
        "justification": "Payment dispute", "case_number": "24-1", "days": 30})
    expect(listing.get_by_role("region", name="Waiting for approval")).to_contain_text("2 conversations for 30 days")
    expect(row(listing, "Vendor payments")).to_contain_text("Waiting for approval")
    expect(row(listing, "Vendor payments").get_by_role("link", name="Open request")).to_have_attribute(
        "href", re.compile(r"/approvals/group/req-1\?group_id=group-a$"))
    expect(listing.get_by_role("button", name=re.compile("^Ask to read "))).to_have_count(0)
    page.screenshot(path=str(SCREENSHOTS / f"waiting-{theme}-{width}.png"))
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_everything_can_be_asked_for_and_says_what_that_means(request_ui):
    listing = open_list(request_ui)
    request = listing.get_by_role("region", name="Your request")
    request.get_by_role("button", name="ask for all of them").click()
    expect(request).to_contain_text("even ones your filters are hiding")
    expect(row(listing, "Vendor payments")).to_contain_text("In your request")
    request.get_by_role("button", name="Choose instead").click()
    expect(listing.get_by_role("button", name="Ask to read Vendor payments")).to_be_visible()
    request.get_by_role("button", name="ask for all of them").click()
    request.get_by_label("Reason").fill("Audit")
    request.get_by_role("button", name="Ask to read all").click()
    expect(row(listing, "Vendor payments")).to_contain_text("Waiting for approval")
    assert request_ui.posts == [("/requests", {
        "coverage": {"mode": "workspace"}, "justification": "Audit", "case_number": "", "days": 7})]


def test_someone_elses_request_waits_beside_the_list_and_does_not_stop_asking(request_ui):
    request_ui.overview["requests"] = [waiting(mine=False, requested_by="Adam", can_decide=True)]
    listing = open_list(request_ui)
    card = listing.get_by_role("region", name="Waiting for approval")
    expect(card).to_contain_text("Adam")
    expect(card.get_by_role("link", name="Review request")).to_be_visible()
    expect(listing.get_by_role("button", name=re.compile("^Ask to read "))).to_have_count(2)


def test_access_is_listed_and_can_be_ended(request_ui):
    request_ui.overview["grants"] = [grant(), grant(id="approval:a2", status="expired", can_end=False, grantee=ADA)]
    page = request_ui.page
    listing = open_list(request_ui)
    card = listing.get_by_role("region", name="Who can read")
    current = card.get_by_role("list", name="Access now")
    expect(current.get_by_role("listitem")).to_have_count(1)
    expect(current).to_contain_text("Olga Owner")
    expect(current).to_contain_text("2 conversations")
    current.get_by_text("Details").click()
    expect(current).to_contain_text("Approved by Ada Admin")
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
    expect(card).to_contain_text("Nobody has access now.")
    assert request_ui.posts[-1][0] in ("/grants/approval:a1/end", "/grants/approval%3Aa1/end")
    card.get_by_text("Past access (2)").click()
    ended = card.get_by_role("list", name="Past access").get_by_role("listitem").first
    expect(ended).to_contain_text("Ended early")
    ended.get_by_text("Details").click()
    expect(ended.get_by_text(re.compile("by Olga Owner"))).to_be_visible()


@pytest.mark.parametrize("width", [1440, 390])
def test_a_reader_can_end_their_access_from_the_conversation(request_ui, width):
    page = request_ui.page
    request_ui.grants, request_ui.overview["grants"] = [grant()], [grant()]
    listing = open_list(request_ui, width=width, height=900)
    expect(row(listing, "Vendor payments")).to_contain_text("days left")
    listing.get_by_role("button", name="Read Vendor payments").click()
    viewer = page.get_by_test_id("granted-conversation")
    access = viewer.get_by_role("complementary", name="Your access")
    end = access.get_by_role("button", name="End your access")
    if width == 390:
        expect(end).to_be_hidden()
        access.get_by_role("button", name="Show details").click()
    end.click()
    dialog = page.get_by_role("dialog", name="End this access?")
    expect(dialog).to_contain_text("You won't be able to read these conversations without a new request")
    dialog.get_by_role("button", name="End access").click()
    expect(viewer).to_have_count(0)
    expect(listing.get_by_role("button", name="Ask to read Vendor payments")).to_be_visible()
    assert len(request_ui.posts) == 1 and request_ui.reads().count("/conversations/conversation-1") == 1


def test_nothing_can_be_asked_while_the_setting_is_off(request_ui):
    request_ui.access_on = False
    listing = open_list(request_ui)
    expect(listing.get_by_role("button", name=re.compile("^Ask to read "))).to_have_count(0)
    expect(listing.get_by_test_id("conversation-access-panel")).to_have_count(0)


NOTICE = "An Owner or Admin of Finance was approved to read one or more of your conversations. They can only read."
REQUEST = {
    "id": "req-1", "group_id": "group-a", "group_name": "Finance", "request_type": "view_workspace_conversations",
    "status": "pending", "requester_id": "olga", "requester_name": "Olga Owner", "requester_email": "olga@example.test",
    "reason": "Payment dispute", "created_at": "2026-12-22T12:00:00+00:00", "expires_at": ENDS, "can_approve": True, "can_deny": True,
    "metadata": {
        "coverage": {"mode": "conversations", "conversation_ids": ["c1", "c2"]}, "days": 30, "case_number": "24-1",
        "conversation_count": 2, "conversations": [
            {"id": "c1", "title": "Vendor <b>payments</b>", "person": "Ana Analyst"}, {"id": "c2", "title": "", "person": "Sam"}],
        "people_to_tell": {"count": 3, "names": ["Ana Analyst", "Sam"]}},
    "conversation_access": {"owner_notice": "approver_decides", "grant": None, "if_approved": {
        "days": 7, "expires_at": ENDS, "notice": {"title": "Your conversation can be read", "message": NOTICE}}},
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


@pytest.mark.parametrize("width, height", [(1440, 1000), (390, 844)])
@pytest.mark.parametrize("tell", [True, False])
def test_the_approver_sees_what_is_asked_and_has_to_choose_who_is_told(decision_ui, tell, width, height):
    page = decision_ui.page
    decision_ui.open("/v2/approvals/group/req-1?group_id=group-a", width=width, height=height)
    expect(page.get_by_role("heading", name="Olga Owner wants to read 2 conversations")).to_be_visible()
    asked = page.get_by_test_id("v2-approval-conversation-access")
    expect(asked).to_contain_text("Payment dispute")
    expect(asked).to_contain_text("olga@example.test \u00b7 Case 24-1")
    # The limit was lowered since the request, so the page says what approving would give now.
    expect(asked).to_contain_text("For 7 days, until")
    expect(asked).to_contain_text("They can't change, export or join them, and masked text and attached files stay hidden.")
    expect(asked.get_by_role("list", name="Conversations").get_by_role("listitem")).to_contain_text(
        ["Vendor <b>payments</b>", "Untitled conversation"])

    decision = page.get_by_test_id("v2-approval-decision")
    choice = decision.get_by_role("group", name=re.compile("^Tell Ana Analyst, Sam and 1 other person\\?"))
    expect(choice.get_by_role("radio")).to_have_count(2)
    expect(choice.get_by_role("radio", checked=True)).to_have_count(0)
    expect(decision.get_by_test_id("v2-approval-notice-preview")).to_contain_text(NOTICE)
    approve = decision.get_by_test_id("v2-approval-approve")
    expect(approve).to_have_text("Approve reading")
    expect(approve).to_be_disabled()
    # Denying needs no answer about telling people.
    expect(decision.get_by_test_id("v2-approval-deny")).to_be_enabled()
    choice.get_by_role("radio", name=re.compile("^Tell them" if tell else "^Don't tell them")).check()
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SCREENSHOTS / f"approve-{'tell' if tell else 'silent'}-{width}.png"))
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    approve.click()
    given = page.get_by_test_id("v2-approval-given-access")
    expect(given).to_contain_text("Access ends")
    expect(page.get_by_role("heading", name="Olga Owner asked to read 2 conversations")).to_be_visible()
    _id, action, body = decision_ui.decisions[0]
    assert action == "approve" and body.get("notify_owner") is tell
    given.get_by_role("button", name="End access for Olga Owner").click()
    page.get_by_role("dialog").get_by_role("button", name="End access").click()
    expect(given).to_contain_text("Access ended")
    assert len(decision_ui.ended) == 1


@pytest.mark.parametrize("rule, count, text", [
    ("always", 3, "Ana Analyst, Sam and 1 other person will be notified, based on your administrator's settings."),
    ("never", 3, "Ana Analyst, Sam and 1 other person will not be notified, based on your administrator's settings."),
    ("approver_decides", 0, "There's nobody else in these conversations to notify."),
])
def test_a_rule_an_administrator_set_is_one_line(decision_ui, rule, count, text):
    page = decision_ui.page
    item = decision_ui.approvals[0]
    item["conversation_access"]["owner_notice"] = rule
    if not count:
        item["metadata"]["people_to_tell"] = {"count": 0, "names": []}
    decision_ui.open("/v2/approvals/group/req-1?group_id=group-a")
    expect(page.get_by_test_id("v2-approval-notify-rule")).to_have_text(text)
    expect(page.get_by_role("radio")).to_have_count(0)
    page.screenshot(path=str(SCREENSHOTS / f"approve-{rule}-{count}.png"))
    page.get_by_test_id("v2-approval-approve").click()
    expect(page.get_by_test_id("v2-approval-given-access")).to_contain_text("Access ends")
    assert "notify_owner" not in decision_ui.decisions[0][2]


def test_an_approval_that_gave_nothing_says_why(decision_ui):
    page = decision_ui.page
    decision_ui.failure = "The conversations were deleted, so there is nothing to read."
    decision_ui.open("/v2/approvals/group/req-1?group_id=group-a")
    page.get_by_test_id("v2-approval-notify-owner").check()
    page.get_by_test_id("v2-approval-approve").click()
    expect(page.get_by_test_id("v2-approval-result")).to_contain_text(decision_ui.failure)
    expect(page.get_by_test_id("v2-approval-decision")).to_have_count(0)
