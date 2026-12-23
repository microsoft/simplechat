# test_classic_map_data_details.py
"""
Browser test for the map data shown in the classic document details rows.
Version: 1.0.400
Implemented in: 1.0.400

A GeoTIFF shows its preview, size, resolution, bands and extent; another map file its format and
features; an ordinary document nothing. Names from a file are text and never markup.
"""

from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "application/single_app/static/js/workspace/map-data-details.js"
RASTER = {
    "id": "doc 1", "file_name": 'dem"><b>.tif', "geo_source_format": "GeoTIFF", "geo_source_crs": "WGS 84 / UTM zone 12N (EPSG:32612)",
    "geo_bbox": [-111.1, 40.6, -111, 40.7], "raster_width": 36000, "raster_height": 24000, "raster_band_count": 1,
    "raster_dtype": "float32", "raster_bands": [{"band": 1, "description": "<i>ground</i>"}], "raster_pixel_size": [0.5, 0.5],
    "raster_pixel_unit": "metre", "raster_render_low": [1508.25], "raster_render_high": [1892], "raster_has_preview": True,
}

pytestmark = pytest.mark.ui


@pytest.fixture
def details(page):
    page.route("**/api/**", lambda route: route.fulfill(status=204))
    page.set_content("<div id='row'></div>")
    page.add_script_tag(path=str(SCRIPT))

    def draw(document, scope="personal", scope_id=None):
        page.evaluate(
            "([doc, scope, id]) => { document.getElementById('row').innerHTML = MapDataDetails.detailsHtml(doc, scope, id); }",
            [document, scope, scope_id],
        )
        return page.locator("#row")

    return draw


def test_a_raster_shows_its_preview_and_facts(details):
    row = details(RASTER, "group", "team 1")
    text = row.inner_text()
    for expected in (
        "Map format: GeoTIFF", "UTM zone 12N", "Pixels: 36000 × 24000", "Pixel size: 0.5 × 0.5 metre",
        "Bands: 1 (float32): <i>ground</i>", "Most values: 1508.25 to 1892", "Extent: West -111.1, south 40.6, east -111, north 40.7",
    ):
        assert expected in text
    image = row.locator("img")
    assert image.get_attribute("src") == "/api/workspace_documents/image_preview?doc_id=doc+1&scope=group&scope_id=team+1"
    assert image.get_attribute("alt") == 'Preview of dem"><b>.tif'
    assert row.locator("b, i").count() == 0


def test_what_is_not_known_is_left_out_or_said(details):
    text = details({**RASTER, "geo_bbox": None, "raster_pixel_size": None, "raster_has_preview": False}).inner_text()
    assert "Extent: Position not known" in text and "Pixel size" not in text
    assert details({**RASTER, "raster_has_preview": False}).locator("img").count() == 0


def test_other_documents(details):
    assert "Features: 0" in details({"id": "1", "geo_source_format": "KML", "geo_feature_count": 0}).inner_text()
    assert details({"id": "2", "file_name": "notes.docx"}).inner_html() == ""
