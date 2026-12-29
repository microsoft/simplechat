# test_v2_case_conversations.py
"""
Browser test for reading the conversations a legal workspace keeps.
Version: 1.0.479
Implemented in: 1.0.479

This test ensures that a legal workspace's Owner finds the case's list with the reader beside it, that
nothing opens by itself and each choice sends one read, that turns the record doesn't open are counted
with a way to ask and no reason, that a phone shows one of the two at a time, that the list works
without titles, and that other groups and a workspace without reading keep the ordinary list. It uses
the built local bundle with intercepted APIs.
"""

import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect

from ui_tests.fixtures.v2_documents_ready import documents_ready_bootstrap  # noqa: F401
from ui_tests.test_v2_conversation_usage import UsageFixture, usage_row

pytestmark = [pytest.mark.ui, pytest.mark.usefixtures("documents_ready_bootstrap")]

SCREENSHOTS = Path(__file__).resolve().parents[1] / "artifacts" / "case_record"
PAGE = "/groups/group-a/conversations"
DANA = {"id": "dana", "display_name": "Dana Whitfield", "email": "dana@example.test"}


def message(number, role, content, **values):
    return {"id": f"m{number}", "role": role, "timestamp": f"2026-12-18T14:0{number}:00+00:00", "content": content,
            "author": "Dana Whitfield" if role == "user" else "Assistant", **values}


class CaseFixture(UsageFixture):
    """A legal workspace whose Owner can read its record, with one conversation partly closed."""

    def __init__(self, page, *, reads=True, titles=True):
        super().__init__(page)
        self.titles = titles
        self.conversation_reads, self.asked, self.waiting = [], [], []
        self.status = 200
        self.requests_on = True
        self.answer = [message(1, "user", "Who paid?"), message(2, "assistant", "Acme paid."), {"closed_turns": 2}]
        self.groups["group-a"]["workspace"].update({
            "name": "Case 12", "workspace_type": "legal", "legal_since": "2026-12-01T09:00:00+00:00",
            "keeps_case_record": True, "case_team_reads": reads,
        })
        self.rows = [
            usage_row(1, conversation_title="Vendor payments" if titles else "", user=DANA, turn_count=3),
            usage_row(2, conversation_title="Second" if titles else "", conversation_state="deleted", turn_count=1),
            usage_row(3, conversation_title="Nightly run" if titles else "", conversation_kind="workflow_run"),
        ]

    def _bootstrap(self):
        payload = super()._bootstrap()
        payload["features"]["enable_workspace_conversation_access_requests"] = self.requests_on
        return payload

    def _route(self, route):
        path = urlsplit(route.request.url).path
        if "/conversation-access/conversations/" in path:
            self.conversation_reads.append(path.rsplit("/", 1)[1])
            closed = sum(entry.get("closed_turns", 0) for entry in self.answer)
            shown = [entry for entry in self.answer if "id" in entry]
            if self.status != 200:
                route.fulfill(status=self.status, json={"error": "This conversation can't be opened right now. Try again.", "code": "x"})
                return
            route.fulfill(json={
                "conversation": {"id": "conversation-1", "kind": "personal", "title": "", "owner": DANA},
                "access": {"basis": "case_record", "grant_id": None, "expires_at": None, "can_ask": self.requests_on},
                "content_scope": "workspace_turns", "messages": self.answer, "message_count": len(shown),
                "closed_turn_count": closed, "truncated": False,
            })
        elif path.endswith("/conversation-access/grants"):
            route.fulfill(json={"grants": []})
        elif path.endswith("/conversation-access/requests"):
            self.asked.append(route.request.post_data_json)
            route.fulfill(status=201, json={"request": {"id": "r1"}})
        elif path.endswith("/conversation-access"):
            route.fulfill(json={"options": {"days": [1, 7], "max_conversations": 200}, "requests": self.waiting, "grants": []})
        elif path.endswith("/conversation-usage"):
            self.usage_reads.append((path, urlsplit(route.request.url).query))
            route.fulfill(json={"conversations": self.rows, "page": 1, "page_size": 25, "total": 3, "titles_shown": self.titles})
        else:
            super()._route(route)


@pytest.mark.parametrize("theme, width, height", [("light", 1440, 900), ("dark", 390, 844)])
def test_an_owner_reads_the_case_record(page, theme, width, height):
    ui = CaseFixture(page)
    ui.open(PAGE, theme=theme, width=width, height=height)
    row = page.get_by_role("button", name=re.compile("^Vendor payments"))
    expect(row).to_be_visible()
    expect(page.get_by_text("No longer in the member's own list")).to_be_visible()
    expect(page.get_by_role("button", name=re.compile("^Nightly run"))).to_have_count(0)
    assert ui.conversation_reads == [], "nothing opens by itself: every read is recorded"

    row.click()
    reader = page.get_by_test_id("case-reader")
    expect(reader.get_by_text("Acme paid.")).to_be_visible()
    expect(reader.get_by_role("note", name="About this conversation")).to_contain_text(
        "You\u2019re reading Case 12\u2019s copy of this conversation.")
    # What is closed is counted, with the way to read it and no reason.
    expect(reader.get_by_text("2 questions hidden", exact=True)).to_be_visible()
    note = reader.get_by_role("note", name="Hidden questions")
    expect(note).to_contain_text("2 questions and their answers are hidden. You can request access, and someone else will review your request.")
    assert not re.search(r"personal|private|source|agreement", note.inner_text())
    assert ui.conversation_reads == ["conversation-1"]
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SCREENSHOTS / f"reading-{theme}-{width}.png"))
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    lists = len(ui.usage_reads)
    if width < 768:
        # One at a time: the reader has the focus, and going back returns to the row without reading the list again.
        expect(row).to_be_hidden()
        expect(reader.get_by_role("heading", name="Vendor payments")).to_be_focused()
        reader.get_by_role("button", name="Back to conversations").click()
        expect(row).to_be_focused()
        expect(reader).to_have_count(0)
    else:
        # Beside each other: the focus stays in the list, and one step back closes whatever is open.
        expect(row).to_be_focused()
        with page.expect_response(re.compile("/conversations/conversation-2")):
            page.get_by_role("button", name=re.compile("^Second")).click()
        expect(reader.get_by_role("heading", name="Second")).to_be_visible()
        assert ui.conversation_reads == ["conversation-1", "conversation-2"]
        page.go_back()
        expect(page.get_by_text("Choose a conversation to read")).to_be_visible()
    assert len(ui.usage_reads) == lists


def test_closed_turns_can_be_asked_for(page):
    ui = CaseFixture(page)
    ui.answer = [{"closed_turns": 3}]
    ui.open(PAGE)
    page.get_by_role("button", name=re.compile("^Vendor payments")).click()
    note = page.get_by_role("note", name="Hidden questions")
    expect(note).to_contain_text("This whole conversation is hidden. You can request access")
    note.get_by_role("button", name="Ask to read").click()
    request = page.get_by_role("region", name="Your request")
    expect(request.get_by_role("heading", name="Your request")).to_be_focused()
    request.get_by_label("Reason").fill("Case review")
    request.get_by_role("button", name="Ask to read 1").click()
    expect(page.get_by_text("Request sent.")).to_be_visible()
    assert ui.asked[0]["coverage"] == {"mode": "conversations", "conversation_ids": ["conversation-1"]}


def test_one_hidden_question_and_no_way_to_ask_are_said_plainly(page):
    ui = CaseFixture(page)
    ui.answer = [message(1, "user", "Who paid?"), message(2, "assistant", "Acme paid."), {"closed_turns": 1}]
    ui.requests_on = False
    ui.open(PAGE)
    page.get_by_role("button", name=re.compile("^Vendor payments")).click()
    note = page.get_by_role("note", name="Hidden questions")
    expect(note).to_have_text("1 question and its answer are hidden. Access requests aren\u2019t available for this conversation.")
    expect(page.get_by_text("1 question hidden", exact=True)).to_be_visible()


def test_a_waiting_request_links_to_its_approval(page):
    ui = CaseFixture(page)
    ui.waiting = [{
        "id": "request-1", "reason": "Case review", "requested_by": "Olga Owner", "mine": True, "conversation_count": 1,
        "days": 7, "case_number": "", "created_at": "2026-12-20T09:00:00+00:00",
        "expires_at": "2026-12-27T09:00:00+00:00", "can_decide": False,
        "coverage": {"mode": "conversations", "conversation_ids": ["conversation-1"]},
    }]
    ui.open(PAGE)
    page.get_by_role("button", name=re.compile("^Vendor payments")).click()
    note = page.get_by_role("note", name="Hidden questions")
    expect(note).to_contain_text("Your request for access is waiting for approval.")
    expect(note.get_by_role("link", name="Open request")).to_have_attribute(
        "href", re.compile(r"/approvals/group/request-1\?group_id=group-a$"))
    expect(note.get_by_role("button", name="Ask to read")).to_have_count(0)


def test_a_read_that_fails_is_explained_and_can_be_tried_again(page):
    ui = CaseFixture(page)
    ui.status = 503
    ui.open(PAGE)
    page.get_by_role("button", name=re.compile("^Vendor payments")).click()
    reader = page.get_by_test_id("case-reader")
    expect(reader.get_by_role("alert")).to_contain_text("can't be opened right now")
    ui.status = 200
    reader.get_by_role("button", name="Retry").click()
    expect(reader.get_by_text("Acme paid.")).to_be_visible()


def test_without_titles_people_and_dates_name_the_conversations(page):
    ui = CaseFixture(page, titles=False)
    ui.open(PAGE)
    expect(page.get_by_role("button", name=re.compile("^Dana Whitfield\u2019s conversation"))).to_be_visible()
    expect(page.get_by_label("Title contains")).to_have_count(0)
    page.get_by_label("Person").select_option("dana")
    page.wait_for_timeout(300)
    assert "user_id=dana" in ui.usage_reads[-1][1]


def test_a_workspace_that_only_keeps_its_record_has_the_ordinary_list(page):
    ui = CaseFixture(page, reads=False)
    ui.open(PAGE)
    expect(page.get_by_test_id("conversation-usage-list")).to_be_visible()
    expect(page.get_by_test_id("case-conversations")).to_have_count(0)


@pytest.mark.parametrize("reads", [True, False])
def test_the_workspace_page_says_who_can_read(page, reads):
    ui = CaseFixture(page, reads=reads)
    ui.open("/groups/group-a")
    page.get_by_role("button", name="What this means").click()
    rules = page.get_by_text("This is a legal workspace, so it is always on legal hold.")
    expect(rules).to_contain_text("The Owner and Admins can read conversations that started after" if reads else "Your conversations are as private as they are in any other group.")
    approval = page.get_by_text("for a limited time if someone else approves")
    expect(approval).to_have_count(0 if reads else 1)
