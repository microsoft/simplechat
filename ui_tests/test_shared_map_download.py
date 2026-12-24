# test_shared_map_download.py
"""
UI test for downloading a shared map from the V2 map panel and the classic map page.
Version: 1.0.449
Implemented in: 1.0.449

This test ensures that both Download menus offer GeoJSON and KML, ask for the version and phases on
screen, save the file under the server's name, say what is left out, can be used from the keyboard, and
show the server's reason when a download is refused. Closed synthetic APIs, no live data.
"""

import json
import re
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from jinja2 import DictLoader, Environment
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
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


# ---------------------------------------------------------------------------
# The classic page
# ---------------------------------------------------------------------------

@pytest.fixture
def classic(page):
    """The real classic template and script, with SimpleChat's routes answered here."""
    base = (
        "<!doctype html><html><head><link rel='stylesheet' href='/static/css/bootstrap.min.css'>{% block head %}{% endblock %}"
        "</head><body>{% block content %}{% endblock %}<script src='/static/js/bootstrap/bootstrap.bundle.min.js'></script>"
        "{% block scripts %}{% endblock %}</body></html>"
    )
    source = (APP / "templates" / "shared_map_viewer.html").read_text(encoding="utf-8")
    html = Environment(loader=DictLoader({"base.html": base, "map.html": source}), autoescape=True).get_template("map.html").render(
        map_id=MAP_ID, conversation_id="conv-1", document_id="", workspace="", as_of_version="", app_settings={"app_title": "T"},
        url_for=lambda _endpoint, filename: f"/static/{filename}",
    )
    seen = {"exports": [], "refuse": None}

    def serve(route):
        address = urlsplit(route.request.url)
        if address.path == "/map":
            route.fulfill(content_type="text/html", body=html)
        elif address.path.startswith("/static/"):
            asset = APP / address.path.lstrip("/")
            route.fulfill(path=str(asset)) if asset.is_file() else route.fulfill(status=404, body="")
        elif address.path.endswith("/snapshot"):
            route.fulfill(json=snapshot(
                phases=PHASES, as_of_version=4, version=4, title=TITLE, tileset_id="microsoft.base.road",
                markers=[{"feature_id": f"F-{n}", "label": f"Stop {n}", "latitude": 40 + n, "longitude": -73, "phase_id": f"P{n}",
                          "color": "#1f77b4", "created_version": 1, "updated_version": 1} for n in (1, 2)], paths=[], areas=[],
            ))
        elif address.path.endswith("/events"):
            route.fulfill(content_type="text/event-stream", body="retry: 60000\n\n")
        elif "/tiles/" in address.path:
            route.fulfill(content_type="image/png", body=TILE)
        elif address.path.endswith("/export"):
            query = parse_qs(address.query)
            seen["exports"].append(query)
            if seen["refuse"]:
                route.fulfill(status=503, json={"error": seen["refuse"]})
            else:
                route.fulfill(body="exported", headers={
                    "Content-Disposition": f'attachment; filename="Field-survey-map-v4.{query["format"][0]}"',
                })
        else:
            route.abort()

    page.route("**/*", serve)
    page.goto("http://simplechat.test/map")
    expect(page.locator("#shared-map-download")).to_be_enabled()
    return page, seen


def test_classic_downloads_the_version_and_phases_on_screen(classic):
    page, seen = classic
    button = page.get_by_role("button", name="Download")
    button.click()
    menu = page.locator(".dropdown-menu")
    expect(menu).to_contain_text("Imagery and photos are not included")
    with page.expect_download() as download:
        menu.get_by_role("button", name=re.compile("^GeoJSON")).click()
    assert download.value.suggested_filename == "Field-survey-map-v4.geojson"
    assert seen["exports"][-1] == {"conversation_id": ["conv-1"], "format": ["geojson"], "as_of_version": ["4"]}

    expect(menu).to_be_hidden()
    page.locator("#shared-map-phase-P2").uncheck()
    button.click()
    with page.expect_download():
        menu.get_by_role("button", name=re.compile("^KML")).click()
    assert seen["exports"][-1]["phases"] == ["P1"]

    seen["refuse"] = "<b>Not now</b>"
    button.click()
    menu.get_by_role("button", name=re.compile("^KML")).click()
    expect(page.locator("#shared-map-alert")).to_have_text("<b>Not now</b>")
    page.locator("#shared-map-phase-P1").uncheck()
    expect(page.locator("#shared-map-download")).to_be_disabled()


def test_an_inline_map_downloads_what_it_shows(page):
    """The classic card's own button, with the module's other imports replaced."""
    script = (APP / "static" / "js" / "chat" / "chat-inline-maps.js").read_text(encoding="utf-8")
    payload = {"title": "Two stops", "markers": [{"label": "<b>A</b>", "latitude": 40, "longitude": -73}], "paths": [], "areas": []}

    def serve(route):
        path = urlsplit(route.request.url).path
        if path == "/":
            route.fulfill(content_type="text/html", body="<!doctype html><div id='host'></div>")
        elif path == "/chat-inline-maps.js":
            route.fulfill(content_type="text/javascript", body=f"{script}\nexport {{ createMapDownloadButton }};")
        else:
            route.fulfill(content_type="text/javascript", body="export const fetchAgentCitationArtifact = null, escapeHtml = String;")

    page.route("**/*", serve)
    page.goto("http://simplechat.test/")
    page.evaluate(
        "async (payload) => { const maps = await import('/chat-inline-maps.js');"
        " document.getElementById('host').append(maps.createMapDownloadButton(payload)); }", payload,
    )
    with page.expect_download() as download:
        page.get_by_role("button", name="Download GeoJSON").click()
    assert download.value.suggested_filename == "Two-stops.geojson"
    document = json.loads(Path(download.value.path()).read_text(encoding="utf-8"))
    assert document["features"][0]["properties"] == {"label": "<b>A</b>"}
