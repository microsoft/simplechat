# test_v2_shared_map_ask_ai.py
"""
Production-SPA coverage for Ask AI on a shared map.
Version: 1.0.386
Implemented in: 1.0.386

The real SPA runs against closed synthetic APIs, with no live data and no model. This test ensures that a person can
describe a change and see it on the map and in History, that a question can start from a feature's popup, that a
follow-up sends what was said before, that a failure stays in the thread and can be retried with the same id, that
someone who can only view is told so, and that the tab isn't there when it isn't offered.
"""

import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "ui_tests"))
sys.path.insert(0, str(ROOT / "ui_tests" / "fixtures"))

from ui_tests.fixtures.shared_map_history import MAP_TITLE  # noqa: E402
from ui_tests.fixtures.workspace_authoring import connect_options  # noqa: E402,F401
from ui_tests.test_v2_map_artifacts import open_map_details  # noqa: E402
from ui_tests.test_v2_shared_map_history import MapHistoryFixture, picture  # noqa: E402

pytestmark = pytest.mark.ui


@pytest.fixture
def ui(page):
    fixture = MapHistoryFixture(page)
    fixture.map.can_ask = True
    yield fixture
    fixture.assert_clean()


def open_map(ui):
    open_map_details(ui, MAP_TITLE).get_by_role("button", name="View", exact=True).click()
    dialog = ui.page.get_by_role("dialog", name=MAP_TITLE)
    expect(dialog.get_by_role("tab", name="Map")).to_be_visible()
    return dialog


def open_ask(ui):
    dialog = open_map(ui)
    dialog.get_by_role("tab", name="Ask AI").click()
    return dialog, dialog.get_by_role("tabpanel", name="Ask AI")


def ask(panel, text):
    box = panel.get_by_role("textbox")
    box.fill(text)
    box.press("Enter")


def reply(text="", *, summary="", view=None, refused=(), places=None, status=200):
    return status, {"reply": text, "summary": summary, "version": None, "change_id": None, "view": view, "refused": list(refused)}, places


def test_a_described_change_is_made_and_listed_in_history(ui):
    ui.map.answers = [
        reply("It is on the map at the position you gave.", summary="Added 1 feature.", places=["F-0002", "F-0003", "F-0004"],
              view={"bounds": [-122.36, 47.598, -122.33, 47.62]}),
        reply("It was the lighthouse.", view={"fit": "all"}),
    ]
    dialog, panel = open_ask(ui)
    expect(panel).to_contain_text("made for everyone who sees this map")
    ask(panel, "Add the fuel dock at 47.598, -122.35")
    expect(panel).to_contain_text("Added 1 feature.")
    expect(dialog).to_contain_text("Version 5 · 3 places")
    picture(ui, "ask-ai-tab", height=764)

    ask(panel, "Which was here first?")
    expect(panel).to_contain_text("It was the lighthouse.")
    first, second = [write["body"] for write in ui.map.writes]
    assert first["instruction"] == "Add the fuel dock at 47.598, -122.35" and first["turns"] == []
    assert second["turns"] == [
        {"role": "user", "content": "Add the fuel dock at 47.598, -122.35"},
        {"role": "assistant", "content": "Added 1 feature.\n\nIt is on the map at the position you gave."},
    ]
    assert first["submission_id"] != second["submission_id"]
    assert all(write["query"] == {"document_id": "map-doc", "workspace": "personal"} for write in ui.map.writes)

    dialog.get_by_role("tab", name="History").click()
    newest = dialog.get_by_role("region", name="History").get_by_role("listitem").first
    expect(newest).to_contain_text("Ask AI")
    expect(newest).to_contain_text("Add the fuel dock at 47.598, -122.35")
    # The thread is still there when the reader comes back to it.
    dialog.get_by_role("tab", name="Ask AI").click()
    expect(panel).to_contain_text("It was the lighthouse.")


def test_a_question_can_start_from_a_features_popup(ui):
    # One place, so the map centers on it.
    ui.map.states[4] = ["F-0002"]
    ui.map.answers = [reply("It was added by the field analyst."), reply("One place.")]
    dialog = open_map(ui)
    canvas = dialog.get_by_role("region", name="Shared map:")
    expect(dialog.get_by_text("Loading map")).to_have_count(0)
    ui.page.wait_for_timeout(500)
    box = canvas.bounding_box()
    canvas.click(position={"x": box["width"] / 2, "y": box["height"] / 2})
    popup_action = dialog.get_by_role("button", name="Ask AI about this")
    expect(popup_action).to_be_visible()
    picture(ui, "ask-ai-popup")
    popup_action.click()
    panel = dialog.get_by_role("tabpanel", name="Ask AI")
    expect(panel).to_contain_text("About Lighthouse")
    ask(panel, "Where did this come from?")
    expect(panel).to_contain_text("It was added by the field analyst.")
    assert ui.map.writes[0]["body"]["subject_feature_id"] == "F-0002"

    panel.get_by_role("button", name="Stop asking about Lighthouse").click()
    ask(panel, "How many places are there?")
    expect(panel).to_contain_text("One place.")
    assert "subject_feature_id" not in ui.map.writes[1]["body"]


def test_what_could_not_be_done_and_a_failure_stay_in_the_thread(ui):
    ui.map.answers = [
        reply("Nothing was changed.", refused=["I need to know where that is."]),
        (502, {"error": "The map assistant couldn't answer. Try again.", "error_code": "provider_failed"}, None),
        reply("Two places."),
    ]
    dialog, panel = open_ask(ui)
    ask(panel, "Add the office")
    expect(panel).to_contain_text("I need to know where that is.")
    expect(dialog).to_contain_text("Version 4 · ")
    ask(panel, "How many places are there?")
    expect(panel).to_contain_text("The map assistant couldn't answer.")
    panel.get_by_role("button", name="Retry").click()
    expect(panel).to_contain_text("Two places.")
    failed, again = [write["body"]["submission_id"] for write in ui.map.writes[1:]]
    assert failed == again


def test_someone_who_can_only_view_can_ask(ui):
    ui.map.can_write = ui.map.can_restore = False
    ui.map.answers = [reply("Two places.")]
    _dialog, panel = open_ask(ui)
    expect(panel).to_contain_text("You can't change it.")
    ask(panel, "How many places are there?")
    expect(panel).to_contain_text("Two places.")


def test_the_tab_is_not_there_when_ask_ai_is_not_offered(ui):
    ui.map.can_ask = False
    ui.map.states[4] = ["F-0002"]
    dialog = open_map(ui)
    expect(dialog.get_by_role("tab", name="History")).to_be_visible()
    expect(dialog.get_by_role("tab", name="Ask AI")).to_have_count(0)
    canvas = dialog.get_by_role("region", name="Shared map:")
    ui.page.wait_for_timeout(500)
    box = canvas.bounding_box()
    canvas.click(position={"x": box["width"] / 2, "y": box["height"] / 2})
    expect(dialog.get_by_text("Lighthouse", exact=True).first).to_be_visible()
    expect(dialog.get_by_role("button", name="Ask AI about this")).to_have_count(0)
