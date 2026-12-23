# test_classic_coordinate_system_choice.py
"""
Browser test for choosing a map file's coordinate system in the classic document lists.
Version: 1.0.399
Implemented in: 1.0.399

This test ensures that the shared helper the classic personal, group and public lists use offers the
choice only for a file that waits for one or was chosen for, that the dialog searches, says where a
choice puts the file and sends it to the document's own workspace, and that text from the file never
becomes markup. The lists themselves are checked for using it.
"""

import json
from pathlib import Path

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[1] / "application" / "single_app"
STATIC = ROOT / "static"
ORIGIN = "http://classic.test"
UTM = {"code": "EPSG:32618", "name": "WGS 84 / UTM zone 18N", "area": "Between 78\u00b0W and 72\u00b0W", "kind": "projected"}
WGS = {"code": "EPSG:4326", "name": "WGS 84", "area": "World.", "kind": "geographic"}
HELD = {
    "id": "doc-1", "file_name": "plots.zip", "status": "Coordinate system needed", "geo_crs_state": "needed",
    "geo_crs_extent": [480000, 4400000, 490000, 4410000], "geo_crs_layers": ["plots"],
}

pytestmark = pytest.mark.ui


@pytest.fixture
def lists(page):
    sent = []

    def answer(route):
        request = route.request
        path = request.url.removeprefix(ORIGIN)
        if path == "/":
            return route.fulfill(content_type="text/html", body="<!doctype html><div id='row'></div>")
        if path.startswith("/api/coordinate-systems?q="):
            found = [UTM] if "utm" in path else [WGS]
            return route.fulfill(json={"coordinate_systems": found})
        sent.append((path, json.loads(request.post_data)))
        if path == "/api/coordinate-systems/placement":
            code = sent[-1][1]["code"]
            return route.fulfill(json={"bounds": [-75.234, 39.75, -75.117, 39.84] if code == UTM["code"] else None, "inside_area": True})
        return route.fulfill(status=202, json={"document_id": "doc-1"})

    page.route(f"{ORIGIN}/**", answer)
    page.goto(f"{ORIGIN}/")
    page.add_style_tag(path=str(STATIC / "css" / "bootstrap.min.css"))
    page.add_script_tag(path=str(STATIC / "js" / "chat" / "bootstrap.bundle.min.js"))
    page.add_script_tag(path=str(STATIC / "js" / "document-status.js"))
    page.add_script_tag(path=str(STATIC / "js" / "document-coordinate-system.js"))
    page.evaluate("document.addEventListener('coordinate-system-chosen', (event) => { window.__chosen = event.detail; })")

    def draw(helper, document, scope="personal", scope_id="", can_choose=True):
        page.evaluate(
            "([helper, ...args]) => { document.getElementById('row').innerHTML = DocumentCoordinateSystem[helper](...args); }",
            [helper, document, scope, scope_id, can_choose],
        )
        return page.locator("#row")

    draw.sent = sent
    return draw


@pytest.mark.parametrize("scope, scope_id, address", [
    ("personal", "", "/api/documents/doc-1/coordinate-system"),
    ("group", "g-1", "/api/groups/g-1/documents/doc-1/coordinate-system"),
    ("public", "w-1", "/api/public-workspaces/w-1/documents/doc-1/coordinate-system"),
])
def test_a_waiting_file_is_given_its_system(page, lists, scope, scope_id, address):
    row = lists("noticeHtml", HELD, scope, scope_id)
    expect(row).to_contain_text("doesn't say which coordinate system it uses")
    row.get_by_role("button", name="Choose coordinate system for plots.zip").click()

    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("Layers without one: plots.")
    expect(dialog).to_contain_text("run from 480000, 4400000 to 490000, 4410000")
    save = dialog.get_by_role("button", name="Use this system")
    expect(save).to_be_disabled()

    dialog.get_by_role("radio", name="WGS 84 (EPSG:4326)").check()
    expect(dialog.get_by_role("status")).to_contain_text("no position in this system")
    dialog.get_by_label("Coordinate system", exact=True).fill("utm 18n")
    dialog.get_by_role("radio", name="WGS 84 / UTM zone 18N").check()
    expect(dialog.get_by_role("status")).to_contain_text("39.750\u00b0 N and 39.840\u00b0 N, 75.234\u00b0 W and 75.117\u00b0 W")
    save.click()
    expect(dialog).to_be_hidden()
    assert lists.sent[-1] == (address, {"code": "EPSG:32618"})
    assert page.evaluate("window.__chosen") == {"documentId": "doc-1", "scopeType": scope}


def test_the_choice_is_offered_only_where_it_applies(lists):
    assert lists("noticeHtml", HELD, can_choose=False).get_by_role("button").count() == 0
    expect(lists("noticeHtml", HELD, can_choose=False)).to_contain_text("Someone who manages this document")
    assert lists("buttonHtml", HELD).get_by_role("button").count() == 1
    assert lists("menuItemHtml", HELD).inner_html() == ""

    chosen = {**HELD, "status": "Processing complete", "geo_crs_state": "assigned", "geo_assigned_crs": "EPSG:32618"}
    assert lists("menuItemHtml", chosen).get_by_role("button", name="Change coordinate system").count() == 1
    declared = {**chosen, "geo_crs_state": ""}
    shared_map = {**chosen, "document_kind": "artifact"}
    failed = {"id": "f", "status": "Error: unreadable"}
    for document in (declared, shared_map, failed):
        for helper in ("noticeHtml", "buttonHtml", "menuItemHtml", "badgeHtml"):
            assert lists(helper, document).inner_html() == "", (helper, document)


def test_text_from_the_file_stays_text(page, lists):
    # xss-check: ignore - hostile text this test proves never becomes markup.
    hostile = '"><img src=x onerror="window.__ran = true">'
    row = lists("noticeHtml", {**HELD, "id": hostile, "file_name": hostile, "geo_crs_note": hostile, "geo_crs_layers": [hostile]})
    assert row.locator("img").count() == 0
    row.get_by_role("button").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text(hostile)
    assert dialog.locator("img").count() == 0
    assert page.evaluate("window.__ran === undefined")


def test_every_classic_list_uses_it():
    assert "js/document-coordinate-system.js" in (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
    for path in ("static/js/workspace/workspace-documents.js", "static/js/public/public_workspace.js", "templates/group_workspaces.html"):
        source = (ROOT / path).read_text(encoding="utf-8")
        for name in ("DocumentCoordinateSystem?.noticeHtml(", "DocumentCoordinateSystem?.menuItemHtml(", "coordinate-system-chosen"):
            assert name in source, (path, name)
        assert "DocumentStatus.isFailure(docStatus)" not in source, path
