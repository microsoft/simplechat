# test_v2_map_document_details.py
"""
Production-SPA coverage for the Map data section of the V2 document details pane.
Version: 1.0.432
Implemented in: 1.0.366

The section shows a map file's source format, coordinate system, conversion and layers, and a
GeoTIFF's size, resolution, bands and extent, whether it can be drawn on a map and the action that asks for one. A
document that is not a map file has no such section. Closed synthetic APIs, no live data.
"""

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

__all__ = ["connect_options"]  # A pytest fixture, found by name.
pytestmark = pytest.mark.ui


def test_map_data_section(provenance_ui):  # noqa: F811
    provenance_ui.workspace_documents["parcels"] = personal_document(
        "parcels", "Parcels", file_name="parcels.zip",
        geo_source_format="Shapefile", geo_source_crs="NAD27 / UTM zone 18N (EPSG:26718)", geo_reprojected=True,
        geo_transformation="Inverse of UTM zone 18N + NAD27 to WGS 84 (6)", geo_transformation_accuracy_m=7,
        geo_feature_count=42, geo_geometry_types=["Polygon"], geo_layer_count=52,
        geo_layers=[{"name": "<b>parcels</b>", "feature_count": 40, "geometry_types": ["Polygon"]}],
    )
    provenance_ui.workspace_documents["points"] = personal_document(
        "points", "Points", file_name="points.kml", geo_source_format="KML",
        geo_source_crs="WGS 84 (EPSG:4326)", geo_reprojected=False, geo_feature_count=1,
    )
    provenance_ui.workspace_documents["elevation"] = personal_document(
        "elevation", "Elevation", file_name="dem.tif", geo_source_format="GeoTIFF",
        geo_source_crs="WGS 84 / UTM zone 12N (EPSG:32612)", geo_bbox=[-111.1, 40.6, -111.0, 40.7],
        raster_width=36000, raster_height=24000, raster_band_count=2, raster_dtype="float32",
        raster_bands=[{"band": 1, "description": "<i>ground</i>"}, {"band": 2, "description": None}],
        raster_pixel_size=[0.5, 0.5], raster_pixel_unit="metre",
        raster_has_preview=True, raster_render_low=[1508.25], raster_render_high=[1892],
    )
    provenance_ui.workspace_documents["site"] = personal_document(
        "site", "Site grid", file_name="site.tif", geo_source_format="GeoTIFF", geo_source_crs="Site grid",
        geo_bbox=None, raster_width=10, raster_height=10, raster_band_count=1, raster_dtype="uint8",
        raster_pixel_size=None,
    )
    previews = []

    def send_preview(route):
        previews.append(route.request.url)
        route.fulfill(content_type="image/svg+xml", body='<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"/>')

    provenance_ui.page.route("**/api/workspace_documents/image_preview?**", send_preview)
    open_documents(provenance_ui)
    section = details_pane(provenance_ui).locator("section", has=provenance_ui.page.get_by_role("heading", name="Map data"))

    show_details(provenance_ui, "Parcels")
    expect(section).to_contain_text("NAD27 / UTM zone 18N (EPSG:26718)")
    expect(section).to_contain_text("NAD27 to WGS 84 (6) (stated accuracy 7 m)")
    expect(section).to_contain_text("<b>parcels</b> (40)")
    expect(section).to_contain_text("and 51 more")

    show_details(provenance_ui, "Points")
    expect(section).to_contain_text("WGS 84 (EPSG:4326)")
    expect(section).not_to_contain_text("Converted")

    show_details(provenance_ui, "Elevation")
    expect(section).to_contain_text("36000 × 24000")
    expect(section).to_contain_text("0.5 × 0.5 metre")
    expect(section).to_contain_text("2 (float32): <i>ground</i>")
    expect(section).to_contain_text("West -111.1, south 40.6, east -111, north 40.7")
    expect(section).not_to_contain_text("Features")
    expect(section).to_contain_text("1508.25 to 1892")
    expect(section.get_by_role("img", name="Preview of dem.tif")).to_be_visible()
    assert previews and all("doc_id=elevation&scope=personal&variant=thumbnail" in url for url in previews)

    show_details(provenance_ui, "Site grid")
    expect(section).to_contain_text("Position not known")
    expect(section).not_to_contain_text("Pixel size")
    expect(section.get_by_role("img")).to_have_count(0)

    show_details(provenance_ui, "Manual upload")
    expect(section).to_have_count(0)


def raster(identifier, title, **fields):
    return personal_document(
        identifier, title, file_name=f"{identifier}.tif", geo_source_format="GeoTIFF", geo_source_crs="WGS 84 (EPSG:4326)",
        geo_bbox=[-111.1, 40.6, -111.0, 40.7], raster_width=100, raster_height=100, raster_band_count=1, raster_dtype="uint8", **fields,
    )


def test_a_raster_is_shown_on_a_map_from_its_details(provenance_ui):  # noqa: F811
    bootstrap = provenance_ui._bootstrap

    def with_layers():
        payload = bootstrap()
        payload["features"]["enable_map_raster_layers"] = True
        return payload

    provenance_ui._bootstrap = with_layers
    provenance_ui.workspace_documents["dem"] = raster("dem", "Elevation", raster_map_status="ready")
    provenance_ui.workspace_documents["polar"] = raster(
        "polar", "Polar", raster_map_status="unavailable", raster_map_reason="It crosses the <b>180° line</b>.")
    provenance_ui.workspace_documents["new"] = raster("new", "New one")
    page = provenance_ui.page
    open_documents(provenance_ui)
    section = details_pane(provenance_ui).locator("section", has=page.get_by_role("heading", name="Map data"))

    show_details(provenance_ui, "Polar")
    expect(section).to_contain_text("Can't be drawn. It crosses the <b>180° line</b>.")
    expect(details_pane(provenance_ui).get_by_role("button", name="Show on map")).to_have_count(0)
    show_details(provenance_ui, "New one")
    expect(section).to_contain_text("Prepared the first time it is shown")

    show_details(provenance_ui, "Elevation")
    expect(section).to_contain_text("Ready")
    details_pane(provenance_ui).get_by_role("button", name="Show on map").click()
    expect(page.get_by_role("textbox", name="Message", exact=True)).to_have_value("Show dem.tif on a map.")
    expect(page.get_by_text("Elevation").first).to_be_visible()


def test_nothing_about_maps_is_offered_while_imagery_layers_are_off(provenance_ui):  # noqa: F811
    provenance_ui.workspace_documents["dem"] = raster("dem", "Elevation", raster_map_status="ready")
    open_documents(provenance_ui)
    section = details_pane(provenance_ui).locator(
        "section", has=provenance_ui.page.get_by_role("heading", name="Map data"))
    show_details(provenance_ui, "Elevation")
    expect(section).to_contain_text("100 × 100")
    expect(section).not_to_contain_text("On maps")
    expect(details_pane(provenance_ui).get_by_role("button", name="Show on map")).to_have_count(0)
