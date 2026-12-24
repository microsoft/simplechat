# test_v2_shared_map_layers.py
"""
Production-SPA coverage for the Layers tab of a shared map.
Version: 1.0.465
Implemented in: 1.0.464

The real SPA runs against closed synthetic APIs, with no live data. This test ensures that the tab lists a map's
imagery with its dates and legends, that hiding a layer, its opacity and the background are the reader's own and are
kept in the browser, that nothing done here writes to the map, that it never covers the map, that it works from the keyboard, that an expired tile
token is renewed by reading the map once, and that a layer that can't be drawn says so while the rest stays up.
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

from ui_tests.fixtures.map_layers import CLASSES, RAMP, TileRoute, layer, tile_token  # noqa: E402
from ui_tests.fixtures.shared_map_history import MAP_TITLE  # noqa: E402
from ui_tests.fixtures.workspace_authoring import connect_options  # noqa: E402,F401
from ui_tests.test_v2_map_artifacts import open_map_details  # noqa: E402
from ui_tests.test_v2_shared_map_history import MapHistoryFixture  # noqa: E402

pytestmark = pytest.mark.ui
SCREENSHOTS = os.environ.get("SIMPLECHAT_DOC_SCREENSHOTS", "")


class LayersFixture(MapHistoryFixture):
    def __init__(self, page):
        super().__init__(page)
        self.tiles = TileRoute()
        self.background = []
        self.token = "first"
        self.reads = 0
        self.renews = False
        self.places = True
        self.hidden = 0
        self.layers = lambda token: [
            layer(1, "Natural color, 24 Aug", token=token, items=["SCENE_A", "SCENE_B"]),
            layer(2, "Vegetation, 24 Aug", token=token, legend=RAMP, opacity=0.8),
            layer(3, "Land cover", token=token, legend=CLASSES, visible=False),
        ]
        answer = self.map.snapshot

        def snapshot(version=None):
            self.reads += 1
            if self.renews and self.reads > 1:
                self.token = "second"
            return {
                **answer(version), "basemaps": ["microsoft.base.road", "microsoft.imagery"], "layers": self.layers(self.token),
                **({} if self.places else {"markers": []}),
                **({"hidden_layer_count": self.hidden} if self.hidden else {}),
            }

        self.map.snapshot = snapshot

    def _dispatch(self, route, entry):
        if "/api/shared-maps/tiles/" in route.request.url:
            self.background.append(route.request.url.split("/tiles/")[1].split("/")[0])
        answer = self.tiles.answer(route.request.url)
        if answer is None:
            super()._dispatch(route, entry)
        elif answer[0] == 200:
            route.fulfill(status=200, content_type="image/webp", body=answer[1])
        else:
            self._json(route, answer[1], answer[0])


@pytest.fixture
def ui(page):
    fixture = LayersFixture(page)
    yield fixture
    fixture.assert_clean()


def open_map(ui):
    open_map_details(ui, MAP_TITLE).get_by_role("button", name="View", exact=True).click()
    dialog = ui.page.get_by_role("dialog", name=MAP_TITLE)
    expect(dialog.get_by_role("tab", name=re.compile("^Layers"))).to_be_visible()
    return dialog


def layers_panel(dialog):
    return dialog.get_by_role("tabpanel", name="Layers", exact=True)


def open_layers(ui):
    dialog = open_map(ui)
    dialog.get_by_role("tab", name="Layers, 3 on this map").click()
    expect(layers_panel(dialog)).to_be_visible()
    return dialog, layers_panel(dialog)


def assert_beside(dialog, panel):
    """The panel and the map share an edge at most."""
    area = dialog.get_by_role("region", name=re.compile("^Shared map:")).bounding_box()
    box = panel.bounding_box()
    apart = (
        box["x"] >= area["x"] + area["width"] - 1 or area["x"] >= box["x"] + box["width"] - 1
        or box["y"] >= area["y"] + area["height"] - 1 or area["y"] >= box["y"] + box["height"] - 1
    )
    assert apart, f"the layers cover the map: {box} over {area}"


def until(ui, condition, message):
    for _ in range(60):
        if condition():
            return
        ui.page.wait_for_timeout(50)
    raise AssertionError(message)


def test_the_tab_lists_the_imagery_with_dates_and_legends(ui):
    dialog, panel = open_layers(ui)
    imagery = panel.get_by_role("region", name="Imagery")
    rows = imagery.get_by_role("listitem")
    expect(rows).to_have_count(3)
    expect(rows.nth(0)).to_contain_text("Land cover")
    expect(rows.nth(1)).to_contain_text("24 Aug 2026")
    expect(rows.nth(2)).to_contain_text("20 Aug 2026 to 24 Aug 2026 · 2 scenes")
    expect(imagery.get_by_role("checkbox", name=re.compile("Land cover"))).not_to_be_checked()

    legend = panel.get_by_role("region", name="Legend")
    expect(legend.get_by_role("img", name="Colors from -0.2 NDVI to 0.8 NDVI")).to_be_visible()
    expect(legend).not_to_contain_text("Trees")
    imagery.get_by_role("checkbox", name=re.compile("Land cover")).check()
    expect(legend).to_contain_text("Trees")
    expect(dialog.get_by_text("Synthetic Sentinel data", exact=True)).to_have_count(1)
    until(ui, lambda: len(ui.tiles.tokens()) == 3, "every shown layer asks for its tiles")
    assert all(re.fullmatch(r"\d+", query[name]) for query in ui.tiles.asked for name in ("z", "x", "y"))
    if SCREENSHOTS:
        ui.page.wait_for_timeout(900)
        dialog.screenshot(path=str(Path(SCREENSHOTS) / "layers-tab.png"))


def test_a_hidden_layer_asks_for_its_picture_only(ui):
    open_layers(ui)
    until(ui, lambda: {tile_token(1, "first"), tile_token(2, "first")} <= ui.tiles.tokens(), "the two shown layers load")
    ui.page.wait_for_timeout(300)
    # The strip of dates has a picture of each dated layer, which is one tile.
    hidden = [(tile["z"], tile["x"], tile["y"]) for tile in ui.tiles.asked if tile["token"] == tile_token(3, "first")]
    assert len(set(hidden)) == 1, hidden


def test_choices_are_the_readers_own_and_are_kept(ui):
    _, panel = open_layers(ui)
    vegetation = panel.get_by_role("listitem").filter(has_text="Vegetation, 24 Aug")
    slider = vegetation.get_by_role("slider", name="Opacity")
    expect(slider).to_have_value("80")
    slider.focus()
    slider.press("ArrowLeft")
    expect(slider).to_have_value("75")
    panel.get_by_role("checkbox", name=re.compile("Natural color")).uncheck()
    panel.get_by_role("radio", name="Satellite").check()
    until(ui, lambda: "microsoft.imagery" in ui.background, "the satellite background loads")
    reads = ui.reads

    # Opening the map again, in a page loaded again, keeps them.
    _, panel = open_layers(ui)
    expect(panel.get_by_role("slider", name="Opacity")).to_have_value("75")
    expect(panel.get_by_role("checkbox", name=re.compile("Natural color"))).not_to_be_checked()
    expect(panel.get_by_role("radio", name="Satellite")).to_be_checked()
    assert ui.reads > reads

    panel.get_by_role("button", name="Hide phase P1: Survey").click()
    panel.get_by_role("button", name="Reset to map defaults").click()
    expect(panel.get_by_role("checkbox", name=re.compile("Natural color"))).to_be_checked()
    expect(panel.get_by_role("radio", name="Road")).to_be_checked()
    expect(panel.get_by_role("button", name="Hide phase P1: Survey")).to_be_visible()
    expect(panel.get_by_role("button", name="Reset to map defaults")).to_have_count(0)
    assert ui.page.evaluate("Object.keys(localStorage).filter((key) => key.startsWith('simplechat.mapLayers.'))") == []
    assert ui.map.writes == [], "nothing in the tab changes the map"


def test_no_background_asks_for_no_background_tiles(ui):
    _, panel = open_layers(ui)
    panel.get_by_role("radio", name="None").check()
    ui.page.wait_for_timeout(300)
    count = len(ui.background)
    panel.get_by_role("button", name="Zoom to Vegetation, 24 Aug").click()
    ui.page.wait_for_timeout(800)
    assert len(ui.background) == count and "none" not in ui.background


def test_the_tab_works_from_the_keyboard(ui):
    dialog = open_map(ui)
    dialog.get_by_role("tab", name="Map", exact=True).press("ArrowRight")
    tab = dialog.get_by_role("tab", name="Layers, 3 on this map")
    expect(tab).to_be_focused()
    expect(tab).to_have_attribute("aria-selected", "true")
    ui.page.keyboard.press("Tab")
    expect(layers_panel(dialog).get_by_role("radio", name="Road")).to_be_focused()


def test_choices_stay_when_another_tab_is_open(ui):
    dialog, panel = open_layers(ui)
    panel.get_by_role("checkbox", name=re.compile("Natural color")).uncheck()
    panel.get_by_role("button", name="Hide phase P1: Survey").click()
    dialog.get_by_role("tab", name="Map", exact=True).click()
    expect(panel).to_have_count(0)
    expect(dialog.get_by_role("slider", name="Timeline")).to_be_visible()
    dialog.get_by_role("tab", name="Layers, 3 on this map").click()
    expect(panel.get_by_role("checkbox", name=re.compile("Natural color"))).not_to_be_checked()
    expect(panel.get_by_role("button", name="Show phase P1: Survey")).to_be_visible()


def test_an_expired_token_reads_the_map_once(ui):
    ui.tiles.expired = {tile_token(number, "first") for number in (1, 2, 3)}
    ui.renews = True
    dialog = open_map(ui)
    until(ui, lambda: tile_token(1, "second") in ui.tiles.tokens() and tile_token(2, "second") in ui.tiles.tokens(), "both layers get a new token")
    ui.page.wait_for_timeout(500)
    # Two layers ran out together. Reading the map for one may start before the other is known, and never more.
    assert ui.reads <= 3
    dialog.get_by_role("tab", name="Layers, 3 on this map").click()
    expect(dialog.get_by_role("button", name=re.compile("^Try loading"))).to_have_count(0)


def test_a_layer_that_fails_says_so_and_the_rest_stays(ui):
    ui.tiles.broken = {2}
    _, panel = open_layers(ui)
    vegetation = panel.get_by_role("listitem").filter(has_text="Vegetation, 24 Aug")
    expect(vegetation).to_contain_text("The imagery catalog couldn't draw this tile.")
    expect(panel.get_by_role("listitem").filter(has_text="Natural color")).not_to_contain_text("Try again")
    if SCREENSHOTS:
        ui.page.wait_for_timeout(600)
        panel.screenshot(path=str(Path(SCREENSHOTS) / "layers-problem.png"))
    ui.tiles.broken = set()
    asked = len(ui.tiles.asked)
    vegetation.get_by_role("button", name="Try loading Vegetation, 24 Aug again").click()
    expect(vegetation).not_to_contain_text("Try again")
    until(ui, lambda: len(ui.tiles.asked) > asked, "the tiles are asked for again")


def test_layers_with_no_token_are_listed_and_not_drawn(ui):
    ui.layers = lambda token: [{name: value for name, value in layer(1, "Natural color").items() if name != "tile_token"}]
    dialog = open_map(ui)
    dialog.get_by_role("tab", name="Layers, 1 on this map").click()
    panel = layers_panel(dialog)
    expect(panel).to_contain_text("Imagery layers are turned off")
    expect(panel.get_by_role("checkbox")).to_be_disabled()
    assert ui.tiles.asked == []


def test_a_reader_is_told_how_many_layers_they_may_not_see(ui):
    ui.hidden = 1
    dialog = open_map(ui)
    dialog.get_by_role("tab", name="Layers, 3 on this map, 1 more layer you don't have permission to see").click()
    note = layers_panel(dialog).get_by_role("region", name="Hidden from you")
    expect(note).to_contain_text("1 more layer you don't have permission to see")
    expect(note).to_contain_text("Its file isn't shared with you, or is no longer available.")
    expect(note.get_by_role("checkbox")).to_have_count(0)
    if SCREENSHOTS:
        until(ui, lambda: ui.tiles.asked, "the imagery loads")
        ui.page.wait_for_timeout(700)
        dialog.screenshot(path=str(Path(SCREENSHOTS) / "shared-map-hidden-layers.png"))


def test_a_map_whose_layers_are_all_hidden_says_so(ui):
    ui.hidden = 2
    ui.layers = lambda _token: []
    dialog = open_map(ui)
    dialog.get_by_role("tab", name="Layers, 2 layers you don't have permission to see").click()
    note = layers_panel(dialog).get_by_role("region", name="Hidden from you")
    expect(note).to_contain_text("2 layers you don't have permission to see")
    expect(note).to_contain_text("Their files aren't shared with you, or are no longer available.")


def test_a_reader_who_sees_every_layer_gets_no_notice(ui):
    _dialog, panel = open_layers(ui)
    expect(panel.get_by_text("permission to see")).to_have_count(0)


def test_a_map_of_imagery_alone_opens_on_it(ui):
    ui.places = False
    open_layers(ui)
    until(ui, lambda: ui.tiles.asked, "the imagery loads")
    # The layers are about a seventh of a degree across, so a map that opened on them asks for close-up tiles.
    assert max(int(query["z"]) for query in ui.tiles.asked) >= 10


def test_the_layers_never_cover_the_map(ui):
    dialog, panel = open_layers(ui)
    assert_beside(dialog, panel)
    # Opening the page sets a desktop window, so the phone size comes after it.
    ui.page.set_viewport_size({"width": 390, "height": 800})
    until(ui, lambda: dialog.bounding_box()["width"] <= 390, "the map fits the phone")
    box, frame = panel.bounding_box(), dialog.bounding_box()
    assert box["x"] >= frame["x"] - 1 and box["x"] + box["width"] <= frame["x"] + frame["width"] + 1
    assert_beside(dialog, panel)
    legend = panel.get_by_role("region", name="Legend")
    legend.scroll_into_view_if_needed()
    expect(legend).to_be_in_viewport()
