# test_shared_map_download.py
"""
UI test for downloading a shared map from the V2 map panel.
Version: 1.0.449
Implemented in: 1.0.449

This test ensures that the Download menu offers GeoJSON and KML, asks for the version and phases on
screen, saves the file under the server's name, says what is left out, can be used from the keyboard, and
shows the server's reason when a download is refused. Closed synthetic APIs, no live data.
"""

import re
import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "ui_tests"), str(ROOT / "ui_tests" / "fixtures")]

from ui_tests.fixtures.workspace_authoring import connect_options  # noqa: E402,F401
from ui_tests.test_v2_map_artifacts import MAP_ID, TILE, TITLE, MapDocumentsFixture, open_map_details, snapshot  # noqa: E402

pytestmark = pytest.mark.ui
PHASES = [
    {"id": "P1", "name": "First visit", "color": "#1f77b4", "feature_count": 1},
    {"id": "P2", "name": "Follow-up", "color": "#fd7e14", "feature_count": 1},
]


class DownloadFixture(MapDocumentsFixture):
    def __init__(self, page):
        super().__init__(page)
        self.snapshot = snapshot(phases=PHASES, as_of_version=4)
        self.exports, self.refuse = [], None

    def _dispatch(self, route, entry):
        if entry.method == "GET" and entry.path == f"/api/shared-maps/{MAP_ID}/export":
            self.exports.append(entry.query)
            if self.refuse:
                self._json(route, {"error": self.refuse, "error_code": "map_server_outdated"}, 503)
                return
            file_format = entry.query["format"][0]
            route.fulfill(
                status=200, content_type="application/octet-stream", body="exported",
                headers={"Content-Disposition": f'attachment; filename="Field-survey-map-v4.{file_format}"'},
            )
        else:
            super()._dispatch(route, entry)


@pytest.fixture
def panel(page):
    fixture = DownloadFixture(page)
    yield fixture
    fixture.assert_clean()


def open_panel(ui):
    open_map_details(ui).get_by_role("button", name="View", exact=True).click()
    dialog = ui.page.get_by_role("dialog", name=TITLE)
    # Phases are shown and hidden in the Layers tab.
    dialog.get_by_role("tab", name="Layers").click()
    expect(dialog.get_by_text("Follow-up")).to_be_visible()
    return dialog


def choose(ui, dialog, label):
    dialog.get_by_role("button", name="Download the map").click()
    menu = ui.page.get_by_role("group", name="Download the map")
    expect(menu).to_contain_text("Imagery and photos are not included")
    with ui.page.expect_download() as download:
        menu.get_by_role("button", name=re.compile(rf"^{label}")).click()
    expect(menu).to_have_count(0)
    return download.value


def test_v2_downloads_the_version_and_phases_on_screen(panel):
    dialog = open_panel(panel)
    saved = choose(panel, dialog, "GeoJSON")
    assert saved.suggested_filename == "Field-survey-map-v4.geojson"
    assert Path(saved.path()).read_text() == "exported"
    assert panel.exports[-1] == {
        "document_id": ["map-doc"], "workspace": ["personal"], "format": ["geojson"], "as_of_version": ["4"],
    }
    dialog.get_by_role("button", name=re.compile("Hide phase P1")).click()
    assert choose(panel, dialog, "KML").suggested_filename == "Field-survey-map-v4.kml"
    assert panel.exports[-1]["phases"] == ["P2"] and panel.exports[-1]["format"] == ["kml"]
    # With nothing on screen there is nothing to download.
    dialog.get_by_role("button", name=re.compile("Hide phase P2")).click()
    expect(dialog.get_by_role("button", name="Download the map")).to_be_disabled()


def test_v2_menu_works_from_the_keyboard(panel):
    dialog = open_panel(panel)
    trigger = dialog.get_by_role("button", name="Download the map")
    trigger.focus()
    panel.page.keyboard.press("Enter")
    menu = panel.page.get_by_role("group", name="Download the map")
    expect(menu.get_by_role("button", name=re.compile("^GeoJSON"))).to_be_focused()
    panel.page.keyboard.press("Escape")
    expect(menu).to_have_count(0)
    expect(trigger).to_be_focused()
    expect(dialog).to_be_visible()


def test_v2_says_why_a_download_was_refused(panel):
    panel.refuse = "Maps can't be downloaded until an admin updates the shared map server."
    dialog = open_panel(panel)
    dialog.get_by_role("button", name="Download the map").click()
    panel.page.get_by_role("group", name="Download the map").get_by_role("button", name=re.compile("^KML")).click()
    expect(dialog.get_by_role("alert")).to_have_text(panel.refuse)
