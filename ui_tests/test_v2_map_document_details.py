# test_v2_map_document_details.py
"""
Production-SPA coverage for the Map data section of the V2 document details pane.
Version: 1.0.366
Implemented in: 1.0.366

The section shows a map file's source format, coordinate system, conversion and layers. A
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

    show_details(provenance_ui, "Manual upload")
    expect(section).to_have_count(0)
