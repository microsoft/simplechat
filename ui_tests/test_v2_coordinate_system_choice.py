# test_v2_coordinate_system_choice.py
"""
Production-SPA coverage for choosing a map file's coordinate system in the V2 details pane.
Version: 1.0.399
Implemented in: 1.0.399

A map file that names no system waits, is not shown as failed or processing, and offers a picker to
its owner. A file a person already chose for can be changed. A file that names its own has no picker.
Closed synthetic APIs, no live data.
"""

import json
import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "ui_tests"), str(ROOT / "ui_tests" / "fixtures")]

from ui_tests.fixtures.workspace_authoring import connect_options  # noqa: E402
from ui_tests.test_v2_document_provenance import (  # noqa: E402
    details_pane, open_documents, personal_document, provenance_ui, show_details,  # noqa: F401
)

__all__ = ["connect_options", "pytestmark"]  # pytest finds both by name.
pytestmark = pytest.mark.ui

UTM = {"code": "EPSG:32618", "name": "WGS 84 / UTM zone 18N", "area": "Northern hemisphere", "kind": "projected"}
WGS = {"code": "EPSG:4326", "name": "WGS 84", "area": "World.", "kind": "geographic"}


def answer_choices(ui, sent):
    def answer(route):
        request = route.request
        if request.method == "GET":
            return route.fulfill(json={"coordinate_systems": [UTM] if "utm" in request.url else [WGS]})
        body = json.loads(request.post_data)
        if request.url.endswith("/placement"):
            return route.fulfill(json={"bounds": [-75.234, 39.75, -75.117, 39.84], "inside_area": False})
        sent.append((request.url.split("/api/")[1], body))
        ui.workspace_documents["plots"].update(status="Queued for processing", percentage_complete=0)
        return route.fulfill(status=202, json={"document_id": "plots", "status": "Queued for processing"})

    ui.page.route("**/api/coordinate-systems**", answer)
    ui.page.route("**/api/coordinate-systems/placement", answer)
    ui.page.route("**/api/documents/plots/coordinate-system", answer)


def test_a_waiting_file_is_given_its_system(provenance_ui):  # noqa: F811
    ui, sent = provenance_ui, []
    ui.workspace_documents["plots"] = personal_document(
        "plots", "Plots", file_name="plots.zip", status="Coordinate system needed", percentage_complete=0,
        geo_crs_state="needed", geo_crs_layers=["<b>plots</b>"], geo_crs_extent=[480000, 4400000, 490000, 4410000],
    )
    answer_choices(ui, sent)
    open_documents(ui)
    show_details(ui, "Plots")
    pane = details_pane(ui)
    section = pane.get_by_role("region", name="Choose a coordinate system")
    expect(pane.get_by_text("Coordinate system needed", exact=True)).to_be_visible()
    expect(section).to_contain_text("Layers without one: <b>plots</b>.")
    expect(section).to_contain_text("run from 480000, 4400000 to 490000, 4410000")
    use = section.get_by_role("button", name="Use this system")
    expect(use).to_be_disabled()
    section.get_by_role("searchbox", name="Coordinate system").fill("utm 18n")
    section.get_by_role("radio", name="WGS 84 / UTM zone 18N").check()
    expect(section.get_by_role("status")).to_contain_text("39.750\u00b0 N and 39.840\u00b0 N")
    expect(section.get_by_role("status")).to_contain_text("outside the area this system is meant for")
    use.click()
    expect(section).to_have_count(0)
    assert sent == [("documents/plots/coordinate-system", {"code": "EPSG:32618"})]


def test_only_a_file_a_person_chose_for_can_be_changed(provenance_ui):  # noqa: F811
    ui = provenance_ui
    common = {"geo_source_format": "Shapefile", "geo_source_crs": "WGS 84 / UTM zone 18N (EPSG:32618)", "status": "Processing complete"}
    ui.workspace_documents["plots"] = personal_document(
        "plots", "Plots", file_name="plots.zip", geo_crs_state="assigned", geo_assigned_crs="EPSG:32618", **common,
    )
    ui.workspace_documents["wells"] = personal_document("wells", "Wells", file_name="wells.zip", geo_crs_state="", **common)
    answer_choices(ui, [])
    open_documents(ui)
    section = details_pane(ui).get_by_role("region", name="Choose a coordinate system")
    show_details(ui, "Plots")
    expect(section).to_contain_text("EPSG:32618 was chosen for it")
    section.get_by_role("button", name="Change coordinate system").click()
    expect(section.get_by_role("radio", name="WGS 84 (EPSG:4326)")).to_be_visible()
    show_details(ui, "Wells")
    expect(section).to_have_count(0)
