# test_v2_shared_map_history.py
"""
Production-SPA coverage for a shared map's History tab.
Version: 1.0.464
Implemented in: 1.0.434

The real SPA runs against closed synthetic APIs, with no live data. This test ensures that everyone who can open a map
sees its history and can look at an earlier version, that undo and restore ask first and appear as new entries, that a
restore made in several parts is carried through, that what an undo left alone is reported, and that someone who may
not restore is offered neither.
"""

import os
import re
import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "ui_tests"))
sys.path.insert(0, str(ROOT / "ui_tests" / "fixtures"))

from ui_tests.fixtures.shared_map_history import MAP_TITLE, SharedMapHistoryServer  # noqa: E402
from ui_tests.fixtures.workspace_authoring import connect_options  # noqa: E402,F401
from ui_tests.test_v2_map_artifacts import MapDocumentsFixture, map_document, open_map_details  # noqa: E402

pytestmark = pytest.mark.ui
# Set to a folder to keep the pictures the documentation uses.
SCREENSHOTS = os.environ.get("SIMPLECHAT_DOC_SCREENSHOTS", "")


class MapHistoryFixture(MapDocumentsFixture):
    def __init__(self, page):
        super().__init__(page)
        self.workspace_documents["map-doc"] = map_document(title=MAP_TITLE)
        self.map = SharedMapHistoryServer()

    def _dispatch(self, route, entry):
        request = route.request
        body = request.post_data_json if request.method == "POST" and request.post_data else None
        answer = None if entry.path.endswith("/events") else self.map.answer(request.method, request.url, body)
        if answer is None:
            super()._dispatch(route, entry)
        elif isinstance(answer[1], bytes):
            route.fulfill(status=answer[0], content_type="image/png", body=answer[1])
        else:
            self._json(route, answer[1], answer[0])


@pytest.fixture
def ui(page):
    fixture = MapHistoryFixture(page)
    yield fixture
    fixture.assert_clean()


def open_history(ui):
    open_map_details(ui, MAP_TITLE).get_by_role("button", name="View", exact=True).click()
    dialog = ui.page.get_by_role("dialog", name=MAP_TITLE)
    dialog.get_by_role("tab", name="History").click()
    history = dialog.get_by_role("region", name="History")
    expect(history.get_by_role("listitem").first).to_be_visible()
    return dialog, history


def picture(ui, name, height=470):
    if SCREENSHOTS:
        ui.page.wait_for_timeout(600)
        # The panel and the part of the map beside it, so the text is readable on a page.
        ui.page.screenshot(path=str(Path(SCREENSHOTS) / f"{name}.png"), clip={"x": 440, "y": 118, "width": 984, "height": height})


def test_history_lists_every_change_and_shows_an_earlier_version(ui):
    dialog, history = open_history(ui)
    entries = history.get_by_role("listitem")
    expect(entries).to_have_count(4)
    expect(entries.nth(0)).to_contain_text("Removed 1 feature")
    expect(entries.nth(0)).to_contain_text("Field analyst, for Avery Stone")
    expect(entries.nth(1)).to_contain_text("Ask AI")
    expect(entries.nth(1)).to_contain_text("Add the depot by the pier")
    expect(entries.nth(3)).to_contain_text("Made the map")
    picture(ui, "history-tab")

    history.get_by_role("button", name="Show the map at version 2").click()
    expect(dialog).to_contain_text("Version 2 of 4")
    expect(history.get_by_role("button", name="Show the map at version 2")).to_have_attribute("aria-pressed", "true")
    history.get_by_role("button", name="Show the map at version 4").click()
    expect(dialog).to_contain_text("Version 4 · ")
    assert ui.map.writes == [], "looking at a version changes nothing"

    # The tabs work from the keyboard.
    dialog.get_by_role("tab", name="History").press("ArrowLeft")
    expect(dialog.get_by_role("tab", name="Layers")).to_be_focused()
    dialog.get_by_role("tab", name="Layers").press("ArrowLeft")
    expect(dialog.get_by_role("tab", name="Map")).to_be_focused()
    expect(dialog.get_by_role("region", name="Timeline")).to_be_visible()


def test_undo_asks_first_and_becomes_a_new_entry(ui):
    dialog, history = open_history(ui)
    history.get_by_role("button", name="Undo the change made in version 4").click()
    confirm = ui.page.get_by_role("dialog", name="Undo this change?")
    expect(confirm).to_contain_text("you can undo it")
    picture(ui, "undo-confirm")
    confirm.get_by_role("button", name="Cancel").click()
    expect(confirm).to_have_count(0)
    assert ui.map.writes == []

    history.get_by_role("button", name="Undo the change made in version 4").click()
    confirm.get_by_role("button", name="Undo", exact=True).click()
    expect(history).to_contain_text("The change was undone.")
    expect(history.get_by_role("listitem").first).to_contain_text("Undid the change made in version 4")
    expect(dialog).to_contain_text("Version 5 · 3 places")
    assert ui.map.writes == [{
        "path": "changes/C-000004/undo", "query": {"document_id": "map-doc", "workspace": "personal"}, "body": None,
    }]
    # The first change made the map, and there is nothing to take back.
    expect(history.get_by_role("button", name="Undo the change made in version 1")).to_have_count(0)


def test_a_restore_in_several_parts_is_one_entry(ui):
    ui.map.parts = 3
    dialog, history = open_history(ui)
    expect(history.get_by_role("button", name="Restore version 4")).to_have_count(0)
    history.get_by_role("button", name="Restore version 2").click()
    confirm = ui.page.get_by_role("dialog", name="Restore version 2?")
    expect(confirm).to_contain_text("Phases, titles and phase names stay")
    confirm.get_by_role("button", name="Restore", exact=True).click()
    expect(history).to_contain_text("Restored version 2.")
    assert [write["body"] for write in ui.map.writes] == [{"to_version": 2, "seen_version": 4}] * 3
    expect(history.get_by_role("listitem")).to_have_count(5)
    expect(history.get_by_role("listitem").first).to_contain_text("Restored version 2")
    expect(history.get_by_role("listitem").first).to_contain_text("Version 7")
    expect(dialog).to_contain_text("Version 7 · 2 places")
    picture(ui, "restored")


def test_a_restore_that_stopped_can_be_carried_on(ui):
    ui.map.parts = 2
    ui.map._rewind("restore", 2)
    dialog, history = open_history(ui)
    expect(dialog).to_contain_text("being put back to an earlier version")
    expect(history.get_by_role("button", name="Undo the change made in version 4")).to_be_disabled()
    history.get_by_role("button", name="Carry on").click()
    expect(history).to_contain_text("Restored version 2.")
    expect(dialog.get_by_text("being put back to an earlier version")).to_have_count(0)


def test_what_an_undo_left_alone_and_a_refusal_are_said(ui):
    ui.map.refuse_undo = True
    _dialog, history = open_history(ui)
    history.get_by_role("button", name="Undo the change made in version 3").click()
    ui.page.get_by_role("dialog", name="Undo this change?").get_by_role("button", name="Undo", exact=True).click()
    expect(history).to_contain_text("Nothing was changed.")
    expect(history).to_contain_text(re.compile("Depot: A later change touched this"))

    # Somebody else changed the map after this page last read it.
    ui.map._add(["F-0004"], {"added": ["F-0004"], "labels": ["Fuel dock"]})
    history.get_by_role("button", name="Restore version 2").click()
    ui.page.get_by_role("dialog", name="Restore version 2?").get_by_role("button", name="Restore", exact=True).click()
    expect(history).to_contain_text("The map changed since you opened it.")
    expect(history.get_by_role("listitem").first).to_contain_text("Fuel dock")


def test_someone_who_may_not_restore_sees_history_only(ui):
    ui.map.can_restore = False
    dialog, history = open_history(ui)
    expect(history.get_by_role("listitem")).to_have_count(4)
    expect(history.get_by_role("button", name=re.compile("^(Undo|Restore)"))).to_have_count(0)
    history.get_by_role("button", name="Show the map at version 2").click()
    expect(dialog).to_contain_text("Version 2 of 4")
    picture(ui, "view-only")
