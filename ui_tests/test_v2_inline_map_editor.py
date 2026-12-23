# test_v2_inline_map_editor.py
"""
UI test for editing a map inside an answer in the V2 chat.
Version: 1.0.390
Implemented in: 1.0.390

This test ensures that a map in an answer can be changed by describing the change, that the card in the chat then shows
the changed map, that its versions are listed and can be gone back to, that nothing is offered when Ask AI on maps is
off, and that a map another participant changed is read again. The real message list, map card, editor and OpenLayers
build run in Chromium with production CSS. Only HTTP answers are synthetic.

Build and run as test_v2_inline_maps.py.
"""

import copy
import os
import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fixtures.shared_map_history import TILE as PALE_TILE  # noqa: E402
from test_v2_inline_maps import (  # noqa: E402,F401
    CONVERSATION,
    ORIGIN,
    MapApi,
    assistant,
    connect_options,
    editor_assets,
    editor_browser,
    map_card,
    map_citation,
    mount_messages,
)

pytestmark = pytest.mark.ui
ARTIFACT = "reply-1_artifact_1"
BASE = f"/api/conversation/{CONVERSATION}/map/{ARTIFACT}"
SCREENSHOTS = os.environ.get("SIMPLECHAT_DOC_SCREENSHOTS", "")
PIER = {"label": "Pier", "description": "", "latitude": 47.605, "longitude": -122.345}
LIGHTHOUSE = {"label": "Lighthouse", "description": "Built 1881", "latitude": 47.62, "longitude": -122.36}


def harbour(*markers):
    return {**map_citation("Harbour", markers=[copy.deepcopy(marker) for marker in markers]), "artifact_id": ARTIFACT}


class EditorApi(MapApi):
    def __init__(self, assets):
        super().__init__(assets)
        self.versions = [("", harbour(PIER, LIGHTHOUSE), {"origin": "original", "timestamp": "2026-12-20T10:00:00Z"})]
        self.current = ""
        self.posts = []

    def add(self, version_id, citation, summary, note):
        self.versions.append((version_id, citation, {
            "origin": "ai", "author_name": "Avery Stone", "note": note, "summary": summary, "timestamp": "2026-12-20T10:05:00Z",
        }))
        self.current = version_id

    def history(self):
        return {"current": self.current, "can_ask": True, "revisions": [{"id": key, **details} for key, _, details in self.versions]}

    def handle(self, route):
        request, path = route.request, route.request.url.split("?")[0].removeprefix(ORIGIN)
        if path == "/api/azure-maps/tile":
            route.fulfill(body=PALE_TILE, content_type="image/png")
        elif path == f"{BASE}/history":
            route.fulfill(json=self.history())
        elif path == f"/api/conversation/{CONVERSATION}/agent-citation/{ARTIFACT}":
            route.fulfill(json={"citation": next(citation for key, citation, _ in self.versions if key == self.current)})
        elif path == f"{BASE}/assist":
            self.posts.append(request.post_data_json)
            self.add("v1", harbour({**PIER, "label": "Pier 9"}, LIGHTHOUSE), "Changed 1 feature", request.post_data_json["instruction"])
            route.fulfill(json={"summary": "Changed 1 feature.", "reply": "The pier is now Pier 9.", "version": 2, "view": None, "refused": []})
        elif path == f"{BASE}/restore":
            self.posts.append(request.post_data_json)
            self.current = request.post_data_json["revision_id"]
            route.fulfill(json=self.history())
        else:
            super().handle(route)


def open_chat(editor_browser, editor_assets, *, enabled=True):
    context = editor_browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    api = EditorApi(editor_assets)
    page.route("**/*", api.handle)
    page.on("pageerror", lambda error: api.errors.append(str(error)))
    mount_messages(page, api, [assistant("reply-1", [harbour(PIER, LIGHTHOUSE)])])
    page.evaluate(
        """(enabled) => {
            const store = window.OrchHarness.stores.bootstrap.useBootstrapStore;
            store.setState((state) => ({ data: { ...state.data, features: { enable_map_ask_ai: enabled } } }));
        }""",
        enabled,
    )
    return context, page, api


@pytest.fixture
def chat(editor_browser, editor_assets):
    context, page, api = open_chat(editor_browser, editor_assets)
    yield page, api
    context.close()
    assert not api.unexpected, f"Unexpected browser requests: {api.unexpected}"
    assert not api.errors, api.errors


def listed(page):
    card = map_card(page, "Harbour").first
    card.get_by_text("List what the map shows", exact=False).or_(card.locator("summary")).first.click()
    return card


def test_a_described_change_shows_on_the_card(chat):
    page, api = chat
    page.get_by_role("button", name="Edit map: Harbour").click()
    editor = page.get_by_role("dialog", name="Edit map: Harbour")
    panel = editor.get_by_role("tabpanel", name="Ask AI")
    expect(panel).to_contain_text("only the version you keep is used as context later")
    box = panel.get_by_role("textbox")
    box.fill("Rename the pier to Pier 9")
    box.press("Enter")
    expect(panel).to_contain_text("The pier is now Pier 9.")
    assert api.posts[0]["instruction"] == "Rename the pier to Pier 9" and api.posts[0]["submission_id"]
    if SCREENSHOTS:
        page.wait_for_timeout(600)
        page.screenshot(path=str(Path(SCREENSHOTS) / "inline-map-editor.png"))

    editor.get_by_role("tab", name="History").click()
    versions = editor.get_by_role("tabpanel", name="History").get_by_role("listitem")
    expect(versions).to_have_count(2)
    expect(versions.first).to_contain_text("Changed 1 feature")
    expect(versions.first).to_contain_text("Avery Stone")
    expect(versions.first).to_contain_text("Showing")
    page.keyboard.press("Escape")
    expect(editor).to_have_count(0)
    expect(listed(page)).to_contain_text("Pier 9")


def test_going_back_to_the_map_the_answer_was_made_with(chat):
    page, api = chat
    api.add("v1", harbour({**PIER, "label": "Pier 9"}), "Changed 1 feature", "Rename the pier")
    page.evaluate("(id) => window.OrchHarness.stores.inlineMaps.useInlineMapStore.getState().noteChange(id)", ARTIFACT)
    page.get_by_role("button", name="Edit map: Harbour").click()
    editor = page.get_by_role("dialog", name="Edit map: Harbour")
    editor.get_by_role("tab", name="History").click()
    editor.get_by_role("button", name="Restore: Made with the answer").click()
    versions = editor.get_by_role("tabpanel", name="History").get_by_role("listitem")
    expect(versions.last).to_contain_text("Showing")
    expect(versions).to_have_count(2)
    assert api.posts == [{"revision_id": ""}]


def test_a_map_someone_else_changed_is_read_again(chat):
    page, api = chat
    api.add("v1", harbour({**PIER, "label": "Pier 9"}, LIGHTHOUSE), "Changed 1 feature", "Rename the pier")
    # What the shared conversation's event handler calls.
    page.evaluate("(id) => window.OrchHarness.stores.inlineMaps.useInlineMapStore.getState().noteChange(id)", ARTIFACT)
    expect(listed(page)).to_contain_text("Pier 9")


def test_no_editor_when_ask_ai_on_maps_is_off(editor_browser, editor_assets):
    context, page, api = open_chat(editor_browser, editor_assets, enabled=False)
    try:
        expect(map_card(page, "Harbour")).to_be_visible()
        expect(page.get_by_role("button", name="Edit map: Harbour")).to_have_count(0)
        assert api.errors == [] and api.unexpected == []
    finally:
        context.close()
