# test_v2_map_data_layers.py
"""
Production-SPA coverage for uploaded map files drawn as data layers on a shared map.
Version: 1.0.468
Implemented in: 1.0.465

The real SPA runs against closed synthetic APIs, with no live data. This test ensures that the Layers tab lists a map's
data layers apart from its imagery with their feature counts, that the legend says what the colors mean, that a click
shows a feature's properties as text, that a layer with too much to draw asks the reader to zoom in, that a hidden
layer loads nothing, that an expired token is renewed by reading the map once, and that a layer whose file is gone
says so while the rest stays up.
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

from ui_tests.fixtures.map_layers import FeatureRoute, data_layer, layer, tile_token, uploaded_raster  # noqa: E402
from ui_tests.fixtures.workspace_authoring import connect_options  # noqa: E402,F401
from ui_tests.test_v2_shared_map_layers import LayersFixture, layers_panel, open_map, until  # noqa: E402

pytestmark = pytest.mark.ui
SCREENSHOTS = os.environ.get("SIMPLECHAT_DOC_SCREENSHOTS", "")
BY_PRIORITY = {
    "type": "categories", "property": "priority", "other_color": "#888780",
    "categories": [{"value": "High", "color": "#a32d2d"}, {"value": "Medium", "color": "#ba7517"}, {"value": "Low", "color": "#3b6d11"}],
}
BY_SCORE = {
    "type": "range", "property": "Risk score", "min": 0, "max": 100, "unit": "points", "other_color": "#888780",
    "stops": [{"value": 0, "color": "#ffffcc"}, {"value": 50, "color": "#fd8d3c"}, {"value": 100, "color": "#800026"}],
}

# A layer an agent made from shapes it computed.
SAVED_FILE = {"type": "generated_vector", "conversation_id": "conv-1", "file_id": "conv-1_generated_file_1", "layer_key": "l0"}


class DataFixture(LayersFixture):
    def __init__(self, page):
        super().__init__(page)
        self.places = False
        self.features = FeatureRoute()
        self.layers = lambda token: [
            layer(1, "Natural color, 24 Aug", token=token),
            data_layer(2, "Survey parcels", token=token, color_by=BY_PRIORITY, label_property="parcel"),
            data_layer(3, "Risk cells", token=token, color_by=BY_SCORE, visible=False, source=SAVED_FILE),
            data_layer(4, "Trails", token=token, feature_count=3, vertex_count=123),
        ]

    def _dispatch(self, route, entry):
        answer = self.features.answer(route.request.url)
        if answer is None:
            super()._dispatch(route, entry)
        else:
            self._json(route, answer[1], answer[0])


@pytest.fixture
def ui(page):
    fixture = DataFixture(page)
    yield fixture
    fixture.assert_clean()


def open_layers(ui):
    dialog = open_map(ui)
    dialog.get_by_role("tab", name=re.compile("^Layers, ")).click()
    expect(layers_panel(dialog)).to_be_visible()
    return dialog, layers_panel(dialog)


def row(panel, title):
    return panel.get_by_role("listitem").filter(has_text=title)


def test_data_layers_have_their_own_part_of_the_tab_and_a_legend(ui):
    dialog, panel = open_layers(ui)
    data = panel.get_by_role("region", name="Data layers")
    expect(data.get_by_role("listitem")).to_have_count(3)
    expect(data.get_by_role("listitem").nth(0)).to_contain_text("Trails")
    expect(row(data, "Survey parcels")).to_contain_text("48 features")
    expect(panel.get_by_role("region", name="Imagery").get_by_role("listitem")).to_have_count(1)

    legend = panel.get_by_role("region", name="Legend")
    expect(legend).to_contain_text("Survey parcels: priority")
    for name in ("High", "Medium", "Low", "Other or none"):
        expect(legend.get_by_text(name, exact=True)).to_be_visible()
    until(ui, lambda: ui.features.tokens() == {tile_token(2, "first"), tile_token(4, "first")}, "the shown layers load")
    ui.page.wait_for_timeout(300)
    assert tile_token(3, "first") not in ui.features.tokens(), "a hidden layer asks for nothing"

    data.get_by_role("checkbox", name=re.compile("Risk cells")).check()
    expect(legend.get_by_role("img", name="Colors from 0 points to 100 points")).to_be_visible()
    expect(legend.get_by_text("No number", exact=True)).to_be_visible()
    until(ui, lambda: tile_token(3, "first") in ui.features.tokens(), "a layer that is turned on loads")
    assert ui.map.writes == [], "nothing in the tab changes the map"
    if SCREENSHOTS:
        row(data, "Risk cells").get_by_role("checkbox").uncheck()
        ui.page.wait_for_timeout(900)
        dialog.screenshot(path=str(Path(SCREENSHOTS) / "data-layers-tab.png"))
        data.get_by_role("checkbox", name=re.compile("Survey parcels")).uncheck()
        data.get_by_role("checkbox", name=re.compile("Risk cells")).check()
        ui.page.wait_for_timeout(900)
        dialog.screenshot(path=str(Path(SCREENSHOTS) / "data-layers-by-number.png"))


def test_a_click_shows_a_features_properties_as_text(ui):
    ui.layers = lambda token: [data_layer(2, "Survey parcels", token=token, color_by=BY_PRIORITY, label_property="parcel")]
    ui.features.one_shape = True
    dialog = open_map(ui)
    until(ui, lambda: ui.features.asked, "the layer loads")
    ui.page.wait_for_timeout(600)
    canvas = dialog.locator(".ol-viewport").bounding_box()
    ui.page.mouse.click(canvas["x"] + canvas["width"] / 2, canvas["y"] + canvas["height"] / 2)
    expect(dialog.get_by_text("Lot <b>1</b>", exact=True)).to_be_visible()
    expect(dialog.get_by_text("Survey parcels", exact=True).first).to_be_visible()
    expect(dialog.get_by_text("<img src=x onerror=alert(1)>", exact=True)).to_be_visible()
    if SCREENSHOTS:
        dialog.screenshot(path=str(Path(SCREENSHOTS) / "data-layer-popup.png"))


def test_a_layer_with_too_much_to_draw_says_to_zoom_in(ui):
    ui.features.whole = False
    ui.features.most = 10
    _, panel = open_layers(ui)
    parcels = row(panel, "Survey parcels")
    expect(parcels.get_by_role("status")).to_have_text("Zoom in to see this layer.")
    expect(parcels.get_by_role("button", name=re.compile("^Try loading"))).to_have_count(0)
    assert all("bbox" in query for query in ui.features.asked)
    if SCREENSHOTS:
        panel.screenshot(path=str(Path(SCREENSHOTS) / "data-layers-zoom-in.png"))
    ui.features.most = 1000
    panel.get_by_role("button", name="Zoom to Survey parcels").click()
    ui.page.wait_for_timeout(500)
    ui.page.locator(".ol-viewport").first.hover(position={"x": 60, "y": 200})
    ui.page.mouse.wheel(0, -400)
    expect(parcels.get_by_role("status")).to_have_count(0)


def test_an_expired_token_reads_the_map_once(ui):
    ui.features.expired = {tile_token(number, "first") for number in (2, 4)}
    ui.renews = True
    dialog = open_map(ui)
    until(ui, lambda: {tile_token(2, "second"), tile_token(4, "second")} <= ui.features.tokens(), "both layers get a new token")
    ui.page.wait_for_timeout(500)
    assert ui.reads <= 3
    dialog.get_by_role("tab", name=re.compile("^Layers, ")).click()
    expect(dialog.get_by_role("button", name=re.compile("^Try loading"))).to_have_count(0)


def test_a_layer_whose_file_is_gone_says_so_and_the_rest_stays(ui):
    ui.features.gone = {2}
    _, panel = open_layers(ui)
    parcels = row(panel, "Survey parcels")
    expect(parcels).to_contain_text("The file behind this layer is no longer available.")
    expect(row(panel, "Trails")).not_to_contain_text("Try again")
    ui.features.gone = set()
    parcels.get_by_role("button", name="Try loading Survey parcels again").click()
    expect(parcels).not_to_contain_text("Try again")


def test_an_uploaded_geotiff_is_listed_with_the_imagery_beside_data_layers(ui):
    catalog_and_files = ui.layers
    ui.layers = lambda token: [*catalog_and_files(token), uploaded_raster(5, "Elevation.tif", token=token)]
    dialog, panel = open_layers(ui)
    imagery = panel.get_by_role("region", name="Imagery")
    expect(imagery.get_by_role("listitem")).to_have_count(2)
    expect(row(imagery, "Elevation.tif")).to_contain_text("No date")
    expect(panel.get_by_role("region", name="Data layers").get_by_role("listitem")).to_have_count(3)
    expect(panel.get_by_role("region", name="Legend").get_by_role("img", name="Colors from 12.5 to 4392")).to_be_visible()
    until(ui, lambda: tile_token(5, "first") in ui.tiles.tokens(), "the raster's tiles load")
    if SCREENSHOTS:
        ui.page.wait_for_timeout(900)
        dialog.screenshot(path=str(Path(SCREENSHOTS) / "geotiff-layer.png"))


def test_a_reader_who_cannot_open_the_geotiff_sees_the_rest_of_the_map(ui):
    catalog_and_files = ui.layers
    ui.layers = lambda token: [*catalog_and_files(token), uploaded_raster(5, "Elevation.tif", token=token)]
    ui.tiles.closed = {5}
    _, panel = open_layers(ui)
    expect(row(panel, "Elevation.tif")).to_contain_text("This file isn't available to you.")
    expect(row(panel, "Natural color")).not_to_contain_text("Try again")
    expect(row(panel, "Survey parcels")).not_to_contain_text("Try again")


def test_layers_with_no_token_are_listed_and_not_drawn(ui):
    ui.layers = lambda token: [{name: value for name, value in data_layer(2, "Survey parcels").items() if name != "tile_token"}]
    _, panel = open_layers(ui)
    expect(panel).to_contain_text("Data layers are turned off")
    expect(panel.get_by_role("checkbox")).to_be_disabled()
    assert ui.features.asked == []
