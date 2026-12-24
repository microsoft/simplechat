# test_v2_inline_map_layers.py
"""
UI test for imagery and data layers on a map inside an answer in the V2 chat.
Version: 1.0.468
Data layers in: 1.0.465
Implemented in: 1.0.464

This test ensures that a map made of imagery alone is drawn, that its layers and legend open under it, never over it,
that another background comes from SimpleChat's own tile proxy, and that an expired tile token is renewed by
reading the stored map again. The real message list, map card and OpenLayers build run in Chromium. Only HTTP answers
are synthetic.

Build and run as test_v2_inline_maps.py.
"""

import os
import re
import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fixtures.map_layers import BOUNDS, RAMP, FeatureRoute, TileRoute, data_layer, layer, tile_token, uploaded_raster  # noqa: E402
from fixtures.shared_map_history import TILE as PALE_TILE  # noqa: E402
from test_v2_inline_maps import (  # noqa: E402,F401
    CONVERSATION,
    ORIGIN,
    MapApi,
    assistant,
    connect_options,
    editor_assets,
    editor_browser,
    map_card,
    map_citation,
    mount_messages,
)

pytestmark = pytest.mark.ui
ARTIFACT = "reply-1_artifact_1"
SCREENSHOTS = os.environ.get("SIMPLECHAT_DOC_SCREENSHOTS", "")
OUTPUT_ONLY = ("id", "status", "created_version", "updated_version")


def imagery_map(token, **extra):
    shown = {**layer(1, "Vegetation, 24 Aug", token=token, legend=RAMP), "order": None}
    return {
        **map_citation(
            "Harbor vegetation", markers=[],
            layers=[{name: value for name, value in shown.items() if name not in OUTPUT_ONLY}],
            view={"center": [(BOUNDS[0] + BOUNDS[2]) / 2, (BOUNDS[1] + BOUNDS[3]) / 2], "zoom": 11, "max_zoom": 15, "fit_to_features": False},
        ),
        **extra,
    }


class LayersApi(MapApi):
    def __init__(self, assets):
        super().__init__(assets)
        self.layer_tiles = TileRoute()
        self.features = FeatureRoute()
        self.reads = 0

    def handle(self, route):
        path = route.request.url.split("?")[0].removeprefix(ORIGIN)
        answer = self.layer_tiles.answer(route.request.url)
        features = self.features.answer(route.request.url)
        if features:
            route.fulfill(status=features[0], json=features[1])
        elif answer and answer[0] == 200:
            route.fulfill(body=answer[1], content_type="image/webp")
        elif answer:
            route.fulfill(status=answer[0], json=answer[1])
        elif path == "/api/azure-maps/tile":
            self.tiles.append(route.request.url)
            route.fulfill(body=PALE_TILE, content_type="image/png")
        elif path == f"/api/conversation/{CONVERSATION}/agent-citation/{ARTIFACT}":
            self.reads += 1
            route.fulfill(json={"citation": imagery_map("second")})
        else:
            super().handle(route)


@pytest.fixture
def chat(editor_browser, editor_assets):
    context = editor_browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    api = LayersApi(editor_assets)
    page.on("pageerror", lambda error: api.errors.append(str(error)))
    page.route("**/*", api.handle)
    yield page, api
    assert api.errors == [] and api.unexpected == []
    context.close()


def until(page, condition, message):
    for _ in range(60):
        if condition():
            return
        page.wait_for_timeout(50)
    raise AssertionError(message)


def test_imagery_alone_is_a_map_with_its_layers(chat):
    page, api = chat
    mount_messages(page, api, [assistant("reply-1", [imagery_map("first")])])
    card = map_card(page, "Harbor vegetation")
    expect(card).to_contain_text("1 imagery layer")
    expect(card).to_contain_text("Synthetic Sentinel data")
    # There is no feature to put in a file.
    expect(card.get_by_role("button", name="Download GeoJSON")).to_have_count(0)
    until(page, lambda: api.layer_tiles.asked, "the imagery loads")

    card.get_by_role("button", name="Layers, 1 on this map").click()
    section = card.get_by_role("region", name="Layers", exact=True)
    expect(section.get_by_role("img", name="Colors from -0.2 NDVI to 0.8 NDVI")).to_be_visible()
    if SCREENSHOTS:
        page.wait_for_timeout(700)
        card.screenshot(path=str(Path(SCREENSHOTS) / "inline-map-layers.png"))
    section.get_by_role("radio", name="Satellite").check()
    until(page, lambda: any("tilesetId=microsoft.imagery" in url for url in api.tiles), "the satellite background loads")
    assert all(re.search(r"token=ui-test", url) for url in api.tiles)
    # It opens under the map, never over it.
    area = card.get_by_role("region", name=re.compile("^Interactive map:")).bounding_box()
    assert section.bounding_box()["y"] >= area["y"] + area["height"] - 1
    section.press("Escape")
    expect(section).to_have_count(0)
    expect(card.get_by_role("button", name="Layers, 1 on this map")).to_be_focused()


def test_a_map_in_an_answer_says_how_many_layers_are_hidden(chat):
    page, api = chat
    citation = imagery_map("first")
    citation["function_result"]["map_payload"]["hidden_layer_count"] = 1
    mount_messages(page, api, [assistant("reply-1", [citation])])
    card = map_card(page, "Harbor vegetation")
    card.get_by_role("button", name="Layers, 1 on this map, 1 more layer you don't have permission to see").click()
    section = card.get_by_role("region", name="Layers", exact=True)
    expect(section.get_by_role("region", name="Hidden from you")).to_contain_text("1 more layer you don't have permission to see")


def test_a_map_in_an_answer_with_only_hidden_layers_is_shown(chat):
    page, api = chat
    citation = imagery_map("first")
    drawn = citation["function_result"]["map_payload"]
    drawn.update(layers=[], hidden_layer_count=1)
    drawn.pop("view")
    mount_messages(page, api, [assistant("reply-1", [citation])])
    card = map_card(page, "Harbor vegetation")
    expect(card).to_contain_text("1 layer you don't have permission to see")
    expect(card.get_by_role("button", name="Layers, 1 layer you don't have permission to see")).to_be_visible()


def test_a_map_of_one_geotiff_draws_it_and_offers_no_feature_file(chat):
    page, api = chat
    citation = imagery_map("first")
    shown = uploaded_raster(1, "Elevation.tif")
    citation["function_result"]["map_payload"]["layers"] = [
        {name: value for name, value in shown.items() if name not in OUTPUT_ONLY},
    ]
    mount_messages(page, api, [assistant("reply-1", [citation])])
    card = map_card(page, "Harbor vegetation")
    expect(card).to_contain_text("1 imagery layer")
    expect(card).to_contain_text("Uploaded file")
    expect(card.get_by_role("button", name="Download GeoJSON")).to_have_count(0)
    until(page, lambda: api.layer_tiles.tokens() == {tile_token(1, "first")}, "the raster's tiles load")
    card.get_by_role("button", name="Layers, 1 on this map").click()
    expect(card.get_by_role("region", name="Imagery")).to_contain_text("Elevation.tif")


def test_an_uploaded_file_is_drawn_over_the_imagery(chat):
    page, api = chat
    citation = imagery_map("first")
    drawn = {name: value for name, value in data_layer(2, "Survey parcels").items() if name not in OUTPUT_ONLY}
    payload = citation["function_result"]["map_payload"]
    payload["layers"].append(drawn)
    mount_messages(page, api, [assistant("reply-1", [citation])])
    card = map_card(page, "Harbor vegetation")
    expect(card).to_contain_text("1 data layer")
    expect(card).to_contain_text("1 imagery layer")
    until(page, lambda: api.features.tokens() == {tile_token(2, "first")}, "the features load")
    card.get_by_role("button", name="Layers, 2 on this map").click()
    expect(card.get_by_role("region", name="Data layers")).to_contain_text("48 features")


def test_an_expired_token_reads_the_stored_map_again(chat):
    page, api = chat
    api.layer_tiles.expired = {tile_token(1, "first")}
    mount_messages(page, api, [assistant("reply-1", [imagery_map("first", artifact_id=ARTIFACT)])])
    until(page, lambda: tile_token(1, "second") in api.layer_tiles.tokens(), "the layer gets a new token")
    page.wait_for_timeout(300)
    assert api.reads == 1


def test_a_map_that_cannot_be_read_again_says_what_to_do(chat):
    page, api = chat
    api.layer_tiles.expired = {tile_token(1, "first")}
    mount_messages(page, api, [assistant("reply-1", [imagery_map("first")])])
    card = map_card(page, "Harbor vegetation")
    card.get_by_role("button", name="Layers, 1 on this map").click()
    expect(card.get_by_role("region", name="Layers", exact=True)).to_contain_text("Reload the page to see it again.")
    assert api.reads == 0
