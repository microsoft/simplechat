# test_v2_map_artifacts.py
"""
Production-SPA coverage for maps in Documents.
Version: 1.0.407
Implemented in: 1.0.367

The real SPA runs against closed synthetic document and shared map APIs, with no live data. This test
ensures that a map in the documents list opens as a live map through its document, that it offers no
file-only action, that its tag can't be removed, that Duplicate starts one copy, and that a map the
person only has a share of, or that was deleted, says what they can do with it.
"""

import base64
import copy
import re
import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "ui_tests"))
sys.path.insert(0, str(ROOT / "ui_tests" / "fixtures"))

from ui_tests.fixtures.workspace_authoring import connect_options  # noqa: E402,F401
from ui_tests.test_v2_document_provenance import (  # noqa: E402
    ProvenanceDocumentsFixture, details_pane, personal_document, show_details,
)

pytestmark = pytest.mark.ui
MAP_ID = "map-0123456789abcdef0123"
TITLE = "Field survey map"
TILE = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==",
)


def map_document(identifier="map-doc", title=TITLE, **overrides):
    record = personal_document(
        identifier, title, file_name=title, file_type="", document_kind="artifact", artifact_type="map",
        artifact_ref={"kind": "shared_map", "map_id": MAP_ID}, tags=["map", "field"], system_tags=["map"],
        abstract="Where the team has been", **overrides,
    )
    record.pop("file_size")
    return record


def snapshot(**overrides):
    return {
        "type": "azure_map", "title": TITLE, "map_id": MAP_ID, "version": 4, "current_version": 4,
        "basemap": "road", "updated_at": "2026-12-20T10:00:00Z", "current_phase_id": "P1", "markers": [], "geojson": {
            "type": "FeatureCollection", "features": [],
        },
        "phases": [{"id": "P1", "name": "First visit", "color": "#1f77b4", "feature_count": 0}],
        "access": {"via": "document", "live": True, "can_write": True, "frozen_reason": ""},
        **overrides,
    }


class MapDocumentsFixture(ProvenanceDocumentsFixture):
    def __init__(self, page):
        super().__init__(page)
        upload = self.workspace_documents["manual-upload"]
        self.workspace_documents.clear()
        self.workspace_documents.update({"map-doc": map_document(), "manual-upload": upload})
        self.snapshot = snapshot()
        self.snapshot_reads = []
        self.duplicates = []

    def _dispatch(self, route, entry):
        path, method = entry.path, entry.method
        if method == "GET" and path == f"/api/shared-maps/{MAP_ID}/snapshot":
            self.snapshot_reads.append(entry.query)
            self._json(route, copy.deepcopy(self.snapshot))
        elif method == "GET" and path == f"/api/shared-maps/{MAP_ID}/events":
            route.fulfill(status=200, content_type="text/event-stream", body="retry: 60000\n\n")
        elif method == "GET" and re.fullmatch(r"/api/shared-maps/tiles/microsoft\.base\.road/\d+/\d+/\d+", path):
            route.fulfill(status=200, content_type="image/png", body=TILE)
        elif method == "POST" and re.fullmatch(r"/api/documents/[^/]+/duplicate", path):
            source = self.workspace_documents[path.split("/")[3]]
            self.duplicates.append(source["id"])
            title = f"{source['title']} (copy)"
            self.workspace_documents["map-copy"] = map_document(
                "map-copy", title, derived_from={"document_id": source["id"], "artifact_version": 4},
                status="Copying the map", percentage_complete=10,
            )
            self._json(route, {"document_id": "map-copy", "title": title, "workspace": "personal", "status": "copying"}, 202)
        else:
            super()._dispatch(route, entry)


@pytest.fixture
def maps_ui(page):
    fixture = MapDocumentsFixture(page)
    yield fixture
    fixture.assert_clean()


def open_map_details(ui, title=TITLE):
    ui.open("/workspace/documents")
    show_details(ui, title)
    return details_pane(ui)


def test_a_map_offers_view_and_no_file_actions(maps_ui):
    ui = maps_ui
    pane = open_map_details(ui)
    for name in ("View", "Duplicate"):
        expect(pane.get_by_role("button", name=name, exact=True)).to_be_visible()
    for name in ("Download", "Extract metadata"):
        expect(pane.get_by_role("button", name=name)).to_have_count(0)
    expect(pane.get_by_role("heading", name="Map", exact=True)).to_be_visible()
    expect(pane.get_by_role("group", name="Origin", exact=True)).to_contain_text("Added")
    for heading in ("File", "Versions"):
        expect(pane.get_by_role("heading", name=heading, exact=True)).to_have_count(0)
    # A file keeps its own section and has nothing to view as a map.
    show_details(ui, "Manual upload")
    expect(details_pane(ui).get_by_role("heading", name="File", exact=True)).to_be_visible()
    expect(details_pane(ui).get_by_role("button", name="View", exact=True)).to_have_count(0)


def test_view_opens_the_live_map_through_the_document(maps_ui):
    ui = maps_ui
    open_map_details(ui).get_by_role("button", name="View", exact=True).click()
    dialog = ui.page.get_by_role("dialog", name=TITLE)
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="Layers").click()
    expect(dialog).to_contain_text("First visit")
    assert ui.snapshot_reads and all(
        query["document_id"] == ["map-doc"] and query["workspace"] == ["personal"] and "conversation_id" not in query
        for query in ui.snapshot_reads
    ), ui.snapshot_reads
    # The first Escape closes the drawer, the second the map.
    ui.page.keyboard.press("Escape")
    expect(dialog.get_by_role("region", name="Layers", exact=True)).to_have_count(0)
    ui.page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)


def test_a_map_that_stopped_says_so(maps_ui):
    ui = maps_ui
    ui.snapshot = snapshot(access={"via": "share", "live": False, "can_write": False, "frozen_reason": "unshared"})
    open_map_details(ui).get_by_role("button", name="View", exact=True).click()
    expect(ui.page.get_by_role("dialog", name=TITLE)).to_contain_text("no longer shared with you")


def test_the_map_tag_has_a_lock_and_no_remove_control(maps_ui):
    ui = maps_ui
    pane = open_map_details(ui)
    expect(pane.get_by_role("button", name=re.compile(r"Remove.*field"))).to_have_count(1)
    expect(pane.get_by_role("button", name=re.compile(r"Remove.*\bmap\b"))).to_have_count(0)


def test_duplicate_starts_one_copy_and_lists_it(maps_ui):
    ui = maps_ui
    open_map_details(ui).get_by_role("button", name="Duplicate", exact=True).click()
    expect(ui.page.get_by_role("button", name=f"Details for {TITLE} (copy)", exact=True)).to_be_visible()
    assert ui.duplicates == ["map-doc"]
    show_details(ui, f"{TITLE} (copy)")
    source = details_pane(ui).get_by_role("group", name="Duplicated from", exact=True)
    expect(source).to_have_text(re.compile(f"{TITLE}$"))
