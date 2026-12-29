# test_v2_memory_offer_card.py
"""
UI test for the memory offer card under a V2 answer.
Version: 1.0.425
Implemented in: 1.0.425

This test ensures that the card a memory change is offered on posts the person's decision and then
shows what the server saved; that a group's memory says so; that Edit opens the memory in a field with Save and Cancel, which
Escape closes; that the buttons wait while a decision is posted; that a refusal is read on the
card; and that a saved line keeps its tick beside the text on a narrow screen. The component, the
chat store and the built CSS are real, and HTTP is answered here.
"""

import json
import os
import re
import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[1]
for _entry in (ROOT, ROOT / "functional_tests"):
    if str(_entry) not in sys.path:
        sys.path.insert(0, str(_entry))

from test_support.versioning import assert_app_version_at_least  # noqa: E402
from ui_tests.fixtures.agent_delegation.harness_build import ensure_bundle  # noqa: E402
from ui_tests.fixtures.playwright_connection import connect_options  # noqa: E402,F401


pytestmark = pytest.mark.ui

FIXTURE = ROOT / "ui_tests" / "fixtures" / "memory_offer"
BUNDLE = FIXTURE / f"harness.bundle.{os.getpid()}.js"
STATIC = ROOT / "application" / "single_app" / "static"
ORIGIN = "http://memory-offer.test"
DECISIONS = "/api/conversations/chat-1/messages/answer-1/memory-changes/"
THURSDAY = "The review board meets on Thursdays at 10."
FRIDAY = "The review board meets on Fridays at 9."


def entry(**changes):
    return {
        "id": "e1", "action": "add", "memory_type": "fact", "value": THURSDAY, "memory_id": None,
        "status": "suggested", "scope_type": "user", "scope_id": "user-1", "updated_at": "", **changes,
    }


@pytest.fixture(scope="module")
def assets():
    index = STATIC / "v2" / "index.html"
    assert index.is_file(), "Build the V2 SPA first: npm --prefix application/v2_ui run build"
    hrefs = re.findall(r'<link\b[^>]*href="([^"]+\.css)"', index.read_text(encoding="utf-8"))
    sheets = [STATIC / href.removeprefix("/static/") for href in hrefs]
    assert sheets and all(sheet.is_file() for sheet in sheets), sheets
    ensure_bundle(entry=FIXTURE / "harness_entry.tsx", bundle=BUNDLE)
    yield sheets
    BUNDLE.unlink(missing_ok=True)
    BUNDLE.with_suffix(".css").unlink(missing_ok=True)


class Card:
    """One answer with memory changes, and a server that holds or answers each decision."""

    def __init__(self, page, sheets):
        self.page, self.sheets = page, sheets
        self.posts, self.unexpected, self.refusal, self.hold = [], [], None, False
        self.memory = []

    def open(self, *memory, content="The review board meets on Thursdays at 10.", theme="light", width=860):
        self.memory = list(memory)
        self.page.set_viewport_size({"width": width, "height": 900})
        self.page.route("**/*", self.handle)
        self.page.goto(f"{ORIGIN}/")
        for sheet in self.sheets:
            self.page.add_style_tag(path=str(sheet))
        self.page.add_script_tag(path=str(BUNDLE))
        self.page.evaluate(
            "([memory, content, theme]) => window.MemoryOfferHarness.show(memory, content, theme)",
            [self.memory, content, theme],
        )
        return self

    def handle(self, route):
        path = route.request.url.removeprefix(ORIGIN)
        if path == "/":
            route.fulfill(content_type="text/html", body='<!doctype html><html lang="en"><body><div id="root"></div></body></html>')
        elif path.startswith(DECISIONS) and route.request.method == "POST":
            self.posts.append((path.removeprefix(DECISIONS), route.request.post_data_json))
            if self.hold:
                self.held = route
            else:
                self.answer(route)
        else:
            self.unexpected.append(path)
            route.fulfill(status=404, content_type="application/json", body="{}")

    def answer(self, route):
        change_id, body = self.posts[-1]
        if self.refusal:
            route.fulfill(status=409, content_type="application/json", body=json.dumps(self.refusal))
            return
        status = {"save": "saved", "dismiss": "dismissed", "undo": "undone"}[body["decision"]]
        self.memory = [
            {**item, "status": status, "value": body.get("value", item["value"])} if item["id"] == change_id else item
            for item in self.memory
        ]
        route.fulfill(content_type="application/json", body=json.dumps({
            "entry": next(item for item in self.memory if item["id"] == change_id),
            "follow_through": {"version": 1, "follow_ups": [], "memory": self.memory},
        }))

    def offer(self, heading):
        return self.page.get_by_role("listitem", name=heading, exact=True)


@pytest.fixture
def card(page, assets):
    harness = Card(page, assets)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    yield harness
    assert errors == []
    assert harness.unexpected == []


def test_version():
    assert_app_version_at_least("1.0.425")


def test_save_posts_the_decision_and_leaves_the_saved_line(card):
    card.open(entry())
    offer = card.offer("Save this to memory?")
    expect(offer).to_contain_text("Saved memories can be used in your other chats.")
    offer.get_by_role("button", name="Save", exact=True).click()
    expect(card.page.get_by_text("Saved to memory:")).to_contain_text(THURSDAY)
    expect(offer).to_have_count(0)
    assert card.posts == [("e1", {"decision": "save"})]

    card.page.get_by_role("button", name="Undo", exact=True).click()
    expect(card.page.get_by_text("Memory change undone.")).to_be_visible()
    assert card.posts[-1] == ("e1", {"decision": "undo"})


def test_a_group_memory_says_who_it_is_for(card):
    group = {"scope_type": "group", "scope_id": "group-1"}
    card.open(
        entry(**group),
        entry(id="e2", action="remove", value="", memory_id="m2", previous_value="Meets in room 4.", **group),
        width=390,
    )
    offer = card.offer("Save this to memory?")
    expect(offer).to_contain_text(
        "This is saved for the whole group, so every member who chats with the group's documents can use it."
    )
    expect(card.offer("Forget this memory?")).to_contain_text("This removes it for the whole group.")
    expect(card.page.get_by_text("your other chats")).to_have_count(0)
    offer.get_by_role("button", name="Save", exact=True).click()
    expect(card.page.get_by_text("Saved to memory:")).to_contain_text(THURSDAY)
    assert card.posts == [("e1", {"decision": "save"})]


def test_two_offers_are_two_cards_and_each_is_decided_alone(card):
    card.open(entry(), entry(id="e2", action="remove", value="", memory_id="m2", previous_value="Meets in room 4."))
    card.offer("Forget this memory?").get_by_role("button", name="Forget", exact=True).click()
    expect(card.page.get_by_text("Removed from memory:")).to_contain_text("Meets in room 4.")
    expect(card.offer("Save this to memory?")).to_be_visible()
    card.offer("Save this to memory?").get_by_role("button", name="Not now", exact=True).click()
    expect(card.offer("Save this to memory?")).to_have_count(0)
    assert card.posts == [("e2", {"decision": "save"}), ("e1", {"decision": "dismiss"})]


def test_edit_changes_what_is_saved(card):
    card.open(entry(action="update", memory_id="m1", previous_value=THURSDAY, value="Meets on Fridays."))
    offer = card.offer("Update this memory?")
    offer.get_by_role("button", name="Edit", exact=True).click()
    field = offer.get_by_role("textbox", name="Memory to save")
    expect(field).to_be_focused()
    expect(field).to_have_value("Meets on Fridays.")
    expect(offer.get_by_role("button")).to_have_text(["Save", "Cancel"])
    expect(offer).to_contain_text(THURSDAY)

    field.fill("   ")
    expect(offer.get_by_role("button", name="Save", exact=True)).to_be_disabled()
    field.press("Enter")
    field.press("Escape")
    expect(field).to_have_count(0)
    expect(offer).to_contain_text("Meets on Fridays.")
    assert card.posts == []

    offer.get_by_role("button", name="Edit", exact=True).click()
    field.fill(f"  {FRIDAY} ")
    offer.get_by_role("button", name="Save", exact=True).click()
    expect(card.page.get_by_text("Updated memory:")).to_contain_text(FRIDAY)
    assert card.posts == [("e1", {"decision": "save", "value": FRIDAY})]


def test_buttons_wait_and_a_refusal_is_read_on_the_card(card):
    card.open(entry())
    card.hold, card.refusal = True, {"error": "This memory change was already decided."}
    offer = card.offer("Save this to memory?")
    offer.get_by_role("button", name="Save", exact=True).click()
    for button in offer.get_by_role("button").all():
        expect(button).to_be_disabled()
    card.answer(card.held)
    expect(offer.get_by_role("alert")).to_have_text("This memory change was already decided.")
    for button in offer.get_by_role("button").all():
        expect(button).to_be_enabled()
    assert card.posts == [("e1", {"decision": "save"})]


def test_a_refused_edit_keeps_what_was_typed(card):
    card.open(entry())
    card.refusal = {"error": "The memory text is too long."}
    offer = card.offer("Save this to memory?")
    offer.get_by_role("button", name="Edit", exact=True).click()
    field = offer.get_by_role("textbox", name="Memory to save")
    field.fill(FRIDAY)
    field.press("Enter")
    expect(offer.get_by_role("alert")).to_have_text("The memory text is too long.")
    expect(field).to_have_value(FRIDAY)


@pytest.mark.parametrize("width", [390, 860])
def test_the_tick_stays_beside_the_first_line_and_nothing_overflows(card, width):
    long_memory = f"{THURSDAY} {FRIDAY} " * 3 + "x" * 90
    card.open(entry(status="saved", value=long_memory), entry(id="e2", value=long_memory), width=width)
    line = card.page.get_by_role("listitem").filter(has_text="Saved to memory:")
    tick, text = line.locator("svg").bounding_box(), line.get_by_text("Saved to memory:").bounding_box()
    assert text["x"] >= tick["x"] + tick["width"], "the text starts to the right of the tick"
    assert abs(tick["y"] - text["y"]) < 8, "the tick is on the first line"
    assert card.page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
