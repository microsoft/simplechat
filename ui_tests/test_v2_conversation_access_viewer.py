# test_v2_conversation_access_viewer.py
"""
Browser test for reading a group's conversation through approved access.
Version: 1.0.420
Implemented in: 1.0.419

This test ensures that Read is offered only on conversations the person has approval for, that
opening one sends one read and takes the list's place, that the conversation is shown with nothing
that edits, downloads, approves or opens part of it, that images are named and never loaded, that
the reader sees until when, why and by whose approval they can read, that Back returns to the list
without reading it again, that a refusal is explained and the list is checked again, and that
nothing is offered while the setting is off. It uses the built local bundle with intercepted APIs.
"""

import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect

from ui_tests.fixtures.v2_documents_ready import documents_ready_bootstrap  # noqa: F401
from ui_tests.test_v2_conversation_usage import UsageFixture, usage_row

pytestmark = [pytest.mark.ui, pytest.mark.usefixtures("documents_ready_bootstrap")]

SCREENSHOTS = Path(__file__).resolve().parents[1] / "artifacts" / "conversation_access"
SETTING = "enable_workspace_conversation_access_requests"
BASE = "/api/workspaces/group/group-a/conversation-access"
ENDS = "2099-01-10T12:00:00+00:00"
ANSWER = """Acme paid <img src=x onerror=alert(1)> (Source: ledger.pdf, Page: 3) [#doc-1_3]. Also (A document from another workspace).

![Site photo](https://images.example.test/site.png)

![North gate](https://images.example.test/north.png)
![South gate](https://images.example.test/south.png)

[Site tour](https://images.example.test/tour.mp4)

- [ ] Check the total

```simpleimage
{"title": "Poster", "prompt": "A poster"}
```

```simplechart
{"version": 1, "kind": "bar", "chartType": "bar", "title": "Payments", "options": {"showDataTable": true}, "table": {"columns": ["Label", "Paid"], "rows": [["Nov", 4]]}, "data": {"labels": ["Nov"], "datasets": [{"label": "Paid", "data": [4]}]}}
```

```mermaid
flowchart LR
  A[Invoice] --> B[Payment]
```
"""


def conversation(**values):
    return {
        "conversation": {"id": "conversation-1", "kind": "personal", "title": "Vendor payments",
                         "owner": {"id": "ana", "display_name": "Ana Analyst", "email": "ana@example.test"}},
        "access": {"grant_id": "approval:a1", "expires_at": ENDS},
        "content_scope": "whole", "other_workspace_count": 1, "hidden_turn_count": 0, "truncated": False,
        "messages": [
            {"id": "m1", "role": "user", "author": "Ana Analyst", "timestamp": "2026-12-01T10:00:00Z",
             "content": "Who paid? <b>now</b>"},
            {"id": "m2", "role": "file", "timestamp": "2026-12-01T10:01:00Z", "file_name": "diary.txt",
             "uploaded": True, "content_shown": False},
            {"id": "m3", "role": "assistant", "author": "Auditor", "model": "gpt", "timestamp": "2026-12-01T10:02:00Z",
             "content": ANSWER, "citations": [
                 {"type": "document", "in_workspace": True, "title": "Ledger 2026", "file_name": "ledger.pdf",
                  "document_id": "doc-1", "citation_id": "doc-1_3", "location_label": "Page", "location_value": "3",
                  "classification": ""},
                 {"type": "document", "in_workspace": False, "title": "A document from another workspace"},
                 {"type": "document", "in_workspace": False, "title": "A document from another workspace"},
             ]},
            {"id": "m4", "role": "user", "author": "Ana Analyst", "timestamp": "2026-12-01T10:03:00Z",
             "content": "", "masked": "all"},
            {"id": "m5", "role": "user", "author": "Ana Analyst", "timestamp": "2026-12-01T10:04:00Z",
             "content": "Call \u27e6masked\u27e7 today", "masked": "part"},
            {"id": "m6", "role": "assistant", "author": "", "model": "", "timestamp": "2026-12-01T10:05:00Z",
             "content": "I rang **\u27e6masked\u27e7** twice.", "masked": "part", "citations": []},
        ],
        **values,
    }


def person(name):
    return {"user_id": name.lower(), "display_name": name, "email": f"{name.lower()}@example.test"}


class AccessFixture(UsageFixture):
    """The group's list with approved access on, and one conversation this person may read."""

    def __init__(self, page):
        self.access_on = True
        self.answer = (200, conversation())
        self.access_calls = []
        self.grants = [{"id": "approval:a1", "status": "active", "granted_at": "2026-12-01T09:00:00+00:00", "expires_at": ENDS,
                        "grantee": person("Olive"), "approved_by": person("Ada"),
                        "justification": "Invoice 4471 was paid twice", "case_number": "24-118",
                        "coverage": {"mode": "conversations", "conversation_ids": ["conversation-1"], "as_of": None}}]
        self.image_loads = []
        super().__init__(page)
        self.rows = [usage_row(1, conversation_title="Vendor payments"), usage_row(2, conversation_title="Holiday rota")]
        page.on("request", lambda request: self.image_loads.append(request.url)
                if "images.example.test" in request.url else None)

    def _bootstrap(self):
        payload = super()._bootstrap()
        payload["features"][SETTING] = self.access_on
        return payload

    def _route(self, route):
        path = urlsplit(route.request.url).path
        if not path.startswith(BASE):
            super()._route(route)
            return
        if path == BASE:
            route.fulfill(json={"options": {"days": [7, 30], "max_conversations": 200}, "requests": [], "grants": []})
            return
        self.access_calls.append((route.request.method, path.removeprefix(BASE)))
        if path.endswith("/grants"):
            route.fulfill(json={"grants": self.grants})
            return
        status, body = self.answer
        route.fulfill(status=status, json=body)

    def reads(self):
        return [path for _method, path in self.access_calls if path != "/grants"]


@pytest.fixture
def access_ui(page):
    return AccessFixture(page)


def open_list(ui, **values):
    ui.open("/groups/group-a/conversations", **values)
    listing = ui.page.get_by_test_id("conversation-usage-list")
    expect(listing.get_by_role("heading", name="Holiday rota")).to_be_visible()
    return listing


@pytest.mark.parametrize("theme, width, height", [("light", 1440, 900), ("dark", 390, 844)])
def test_an_approved_conversation_can_be_read_and_nothing_else(access_ui, theme, width, height):
    page = access_ui.page
    listing = open_list(access_ui, theme=theme, width=width, height=height)
    read = listing.get_by_role("button", name=re.compile("^Read "))
    expect(read).to_have_count(1)
    expect(read).to_have_accessible_name("Read Vendor payments")
    assert access_ui.reads() == []

    listed = len(access_ui.usage_reads)
    read.click()
    viewer = page.get_by_test_id("granted-conversation")
    expect(viewer.get_by_role("heading", name="Vendor payments")).to_be_focused()
    expect(listing).to_be_hidden()
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(viewer.get_by_text("Who paid? <b>now</b>")).to_be_visible()
    expect(viewer.get_by_text("Read only", exact=True)).to_be_visible()
    expect(viewer.get_by_text(re.compile(r"^[\d,]+ days left$"))).to_be_visible()
    # What is hidden keeps its place, and a masked passage is labelled where it was.
    expect(viewer.get_by_text("diary.txt \u00b7 content not shown")).to_be_visible()
    expect(viewer.get_by_text("Whole message masked")).to_have_count(1)
    expect(viewer.get_by_title("Masked content")).to_have_count(2)
    expect(viewer.get_by_text("Call masked today")).to_have_count(1)
    expect(viewer.get_by_text("\u27e6")).to_have_count(0)
    expect(viewer.get_by_text("ledger.pdf, Page 3")).to_be_visible()
    expect(viewer.get_by_text("[Image not shown: Site photo]")).to_be_visible()
    # A run of images would be a gallery and a clip a player; neither loads here.
    expect(viewer.get_by_text("[Image not shown: North gate]")).to_be_visible()
    expect(viewer.get_by_role("link", name="Site tour")).to_have_attribute("target", "_blank")
    expect(viewer.get_by_text("An image was proposed here. It is not shown.")).to_be_visible()
    expect(viewer.get_by_text("Payments", exact=True)).to_be_visible()
    expect(viewer.get_by_role("checkbox")).to_be_disabled()
    expect(viewer.get_by_role("button", name="Make the diagram larger")).to_be_visible()

    # Beside the messages, or above them where there is no room, with the facts opened on request.
    access = viewer.get_by_role("complementary", name="Your access")
    expect(access.get_by_text("You can't change, export or join it")).to_be_visible()
    details = access.get_by_role("button", name="Show details")
    if width < 1024:
        expect(access.get_by_text("Invoice 4471 was paid twice")).to_be_hidden()
        details.click()
    else:
        expect(details).to_be_hidden()
    for fact in ("Ana Analyst", "Invoice 4471 was paid twice", "24-118", "Ada", "Masked text in 3 messages",
                 "Content of 1 attached file"):
        expect(access.get_by_text(fact, exact=True)).to_be_visible()

    # Going back, the diagram's zoom and the chart's data are all there is to press.
    names = [button.get_attribute("aria-label") or button.inner_text().strip() for button in viewer.get_by_role("button").all()]
    assert [name for name in names if re.search("edit|png|download|export|expand|style|colou?r|approve|copy|reply", name, re.I)] == []
    expect(viewer.get_by_role("textbox")).to_have_count(0)
    expect(viewer.locator("img, video, audio")).to_have_count(0)
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SCREENSHOTS / f"viewer-{theme}-{width}.png"))

    expect(viewer.get_by_role("link", name="Ledger 2026, page 3")).to_have_attribute(
        "href", re.compile(r"/groups/group-a/documents\?document_id=doc-1$"))
    expect(viewer.get_by_text("and 2 documents from another workspace")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    # The title and the time left stay in view while the messages scroll.
    viewer.get_by_text("I rang").scroll_into_view_if_needed()
    expect(viewer.get_by_text(re.compile("days left$"))).to_be_in_viewport()
    page.screenshot(path=str(SCREENSHOTS / f"viewer-{theme}-{width}-scrolled.png"))

    viewer.get_by_role("button", name="Back to conversations").click()
    expect(viewer).to_have_count(0)
    expect(read).to_be_focused()
    # Every read is recorded, so opening once must read once, going back must not read the list
    # again, and nothing may write.
    assert access_ui.reads() == ["/conversations/conversation-1"]
    assert len(access_ui.usage_reads) == listed
    assert {method for method, _path in access_ui.access_calls} == {"GET"}
    assert access_ui.image_loads == []


def test_a_narrow_page_puts_the_access_above_the_messages(access_ui):
    open_list(access_ui, width=1024, height=768).get_by_role("button", name="Read Vendor payments").click()
    viewer = access_ui.page.get_by_test_id("granted-conversation")
    access = viewer.get_by_role("complementary", name="Your access")
    expect(access.get_by_role("button", name="Show details")).to_be_visible()
    messages = viewer.get_by_role("list", name="Messages").bounding_box()
    panel = access.bounding_box()
    assert messages["y"] >= panel["y"] + panel["height"]
    assert messages["width"] >= 400


def test_the_browsers_back_button_returns_to_the_list(access_ui):
    listing = open_list(access_ui)
    listing.get_by_role("button", name="Read Vendor payments").click()
    expect(access_ui.page.get_by_test_id("granted-conversation").get_by_text("Who paid?")).to_be_visible()
    access_ui.page.go_back()
    expect(access_ui.page.get_by_test_id("granted-conversation")).to_have_count(0)
    expect(listing.get_by_role("button", name="Read Vendor payments")).to_be_focused()


def test_a_restricted_or_cut_conversation_says_so(access_ui):
    access_ui.answer = (200, conversation(content_scope="workspace_turns", hidden_turn_count=3, truncated=True))
    open_list(access_ui).get_by_role("button", name="Read Vendor payments").click()
    viewer = access_ui.page.get_by_test_id("granted-conversation")
    note = viewer.get_by_role("note")
    expect(note).to_contain_text("3 other questions are hidden")
    expect(note).to_contain_text("only the first part is shown")
    expect(viewer.get_by_role("complementary").get_by_text("3 questions that didn\u2019t use this group's documents")).to_be_visible()


def test_a_long_list_of_sources_opens_on_request(access_ui):
    value = conversation()
    value["messages"] = [{"id": "m1", "role": "assistant", "timestamp": "2026-12-01T10:00:00Z", "content": "Done.", "citations": [
        {"type": "tool", "title": f"Tool {number}", "outcome": None, "success": number != 1} for number in range(1, 9)]}]
    access_ui.answer = (200, value)
    open_list(access_ui).get_by_role("button", name="Read Vendor payments").click()
    viewer = access_ui.page.get_by_test_id("granted-conversation")
    expect(viewer.get_by_text("Tool: Tool 1 (did not succeed)")).to_be_visible()
    expect(viewer.get_by_text("Tool: Tool 8")).to_have_count(0)
    viewer.get_by_role("button", name="Show all 8 sources").click()
    expect(viewer.get_by_text("Tool: Tool 8")).to_be_visible()


def test_a_refusal_is_explained_and_the_list_checked_again(access_ui):
    listing = open_list(access_ui)
    access_ui.answer = (403, {"error": "You don't have approved access to this conversation.", "code": "refused"})
    access_ui.grants = []
    listing.get_by_role("button", name="Read Vendor payments").click()
    viewer = access_ui.page.get_by_test_id("granted-conversation")
    expect(viewer.get_by_role("heading", name="Vendor payments")).to_be_visible()
    expect(viewer.get_by_role("alert")).to_contain_text("You don't have approved access")
    assert access_ui.reads() == ["/conversations/conversation-1"]
    viewer.get_by_role("button", name="Back to conversations").click()
    expect(listing.get_by_role("heading", name="Vendor payments")).to_be_visible()
    expect(listing.get_by_role("button", name=re.compile("^Read "))).to_have_count(0)


def test_the_conversation_goes_when_the_access_ends(access_ui):
    page = access_ui.page
    listing = open_list(access_ui)
    ends = page.evaluate("new Date(Date.now() + 6000).toISOString()")
    access_ui.answer = (200, conversation(access={"grant_id": "approval:a1", "expires_at": ends}))
    listing.get_by_role("button", name="Read Vendor payments").click()
    viewer = page.get_by_test_id("granted-conversation")
    expect(viewer.get_by_text("Who paid?")).to_be_visible()
    expect(viewer.get_by_text("Less than an hour left")).to_be_visible()
    expect(viewer.get_by_role("alert")).to_contain_text("has ended", timeout=20000)
    expect(viewer.get_by_text("Who paid?")).to_have_count(0)


def test_nothing_is_offered_or_asked_while_the_setting_is_off(access_ui):
    access_ui.access_on = False
    listing = open_list(access_ui)
    expect(listing.get_by_role("button", name=re.compile("^Read "))).to_have_count(0)
    expect(listing.get_by_text("needs approval from a different person")).to_have_count(0)
    assert access_ui.access_calls == []
