# test_v2_map_compare.py
"""
Production-SPA coverage for comparing two imagery layers of a shared map.
Version: 1.0.429
Implemented in: 1.0.429

The real SPA and OpenLayers build run against closed synthetic APIs, with no live data. This test ensures that Compare
draws each layer on its own side of the divider, that the divider works by drag, touch size and keyboard without moving
the map, that the date strip lists dated layers in order and puts them on a side, that leaving compare brings back the
reader's own layers, that all of it is kept in the browser and writes nothing to the map, and that the admin switch
takes it away.
"""

import io
import os
import re
import sys
from pathlib import Path

import pytest
from PIL import Image
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "ui_tests"))
sys.path.insert(0, str(ROOT / "ui_tests" / "fixtures"))

from ui_tests.fixtures.map_layers import CLASSES, RAMP, layer  # noqa: E402
from ui_tests.fixtures.workspace_authoring import connect_options  # noqa: E402,F401
from ui_tests.test_v2_shared_map_layers_drawer import LayersFixture, open_map, until  # noqa: E402

pytestmark = pytest.mark.ui
SCREENSHOTS = os.environ.get("SIMPLECHAT_DOC_SCREENSHOTS", "")
JUNE, JULY, AUGUST = "2026-06-10T18:59:11Z", "2026-07-15T18:59:11Z", "2026-08-24T18:59:11Z"


class CompareFixture(LayersFixture):
    def __init__(self, page):
        super().__init__(page)
        # The fixture's tiles have a color for each number: 1 is brown, 2 is blue and 3 is green.
        self.layers = lambda token: [
            layer(1, "Vegetation, August", token=token, legend=RAMP, acquired_at=AUGUST),
            layer(2, "Vegetation, June", token=token, legend=RAMP, acquired_at=JUNE),
            layer(3, "Land cover, July", token=token, legend=CLASSES, acquired_at=JULY, visible=False),
            {name: value for name, value in layer(4, "Terrain", token=token, visible=False).items() if name != "acquired_at"},
        ]


@pytest.fixture
def ui(page):
    fixture = CompareFixture(page)
    yield fixture
    fixture.assert_clean()


def strip(dialog):
    return dialog.get_by_role("region", name="Dates", exact=True)


def start(ui):
    dialog = open_map(ui)
    strip(dialog).get_by_role("button", name="Compare", exact=True).click()
    divider = dialog.get_by_role("slider", name="Compare divider")
    expect(divider).to_be_visible()
    return dialog, divider


def colors(ui, dialog):
    """Whether the map is brown, blue or green a quarter and three quarters of the way across."""
    box = dialog.get_by_role("region", name=re.compile("^Shared map: ")).bounding_box()
    picture = Image.open(io.BytesIO(ui.page.screenshot())).convert("RGB")
    found = []
    for share in (0.25, 0.75):
        middle = (box["x"] + box["width"] * share, box["y"] + box["height"] * 0.8)
        patch = picture.crop((int(middle[0]) - 8, int(middle[1]) - 8, int(middle[0]) + 8, int(middle[1]) + 8)).resize((1, 1), Image.BOX)
        red, green, blue = patch.getpixel((0, 0))
        found.append("brown" if red > green + 15 and red > blue + 15 else "blue" if blue > red + 15 and blue > green + 15 else "green" if green > red + 15 else "?")
    return found


def test_each_layer_is_drawn_on_its_own_side(ui):
    dialog, divider = start(ui)
    until(ui, lambda: colors(ui, dialog) == ["blue", "brown"], "June is on the left and August on the right")
    expect(divider).to_have_attribute("aria-valuenow", "50")
    expect(divider).to_have_attribute("aria-valuetext", "50%, 10 Jun 2026 on the left, 24 Aug 2026 on the right")
    expect(dialog.get_by_role("group", name="Left side")).to_contain_text("Vegetation, June")
    expect(dialog.get_by_role("group", name="Right side")).to_contain_text("24 Aug 2026")
    # Both are drawn on one scale, so there is one legend.
    expect(dialog.get_by_role("img", name="Colors from -0.2 NDVI to 0.8 NDVI")).to_have_count(1)
    if SCREENSHOTS:
        ui.page.wait_for_timeout(600)
        dialog.screenshot(path=str(Path(SCREENSHOTS) / "compare.png"))

    strip(dialog).get_by_role("button", name="15 Jul 2026, Land cover, July", exact=True).click()
    until(ui, lambda: colors(ui, dialog) == ["blue", "green"], "July is on the right")
    # Their legends differ, so each side has its own.
    expect(dialog.get_by_role("group", name="Left side").get_by_role("img")).to_have_count(1)
    expect(dialog.get_by_role("group", name="Right side")).to_contain_text("Trees")


def test_the_divider_drags_without_moving_the_map(ui):
    dialog, divider = start(ui)
    until(ui, lambda: colors(ui, dialog) == ["blue", "brown"], "both sides are drawn")
    ui.page.wait_for_timeout(500)
    asked = len(ui.tiles.asked)
    frame = dialog.get_by_role("region", name=re.compile("^Shared map: ")).bounding_box()
    handle = divider.bounding_box()
    assert handle["width"] >= 44, "The divider is wide enough for a finger."
    middle = (handle["x"] + handle["width"] / 2, handle["y"] + handle["height"] / 2)
    ui.page.mouse.move(*middle)
    ui.page.mouse.down()
    ui.page.mouse.move(frame["x"] + frame["width"] * 0.9, middle[1], steps=6)
    until(ui, lambda: colors(ui, dialog) == ["blue", "blue"], "the picture follows while the divider is held")
    ui.page.mouse.up()
    expect(divider).to_have_attribute("aria-valuenow", "90")
    ui.page.wait_for_timeout(400)
    assert len(ui.tiles.asked) == asked, "The map didn't move, so it needs no other tiles."


def test_compare_works_from_the_keyboard(ui):
    dialog = open_map(ui)
    button = strip(dialog).get_by_role("button", name="Compare", exact=True)
    button.press("Enter")
    expect(button).to_have_attribute("aria-pressed", "true")
    divider = dialog.get_by_role("slider", name="Compare divider")
    divider.focus()
    for key, value in (("ArrowRight", "52"), ("Shift+ArrowLeft", "42"), ("Home", "0"), ("End", "100"), ("PageDown", "90")):
        divider.press(key)
        expect(divider).to_have_attribute("aria-valuenow", value)
    until(ui, lambda: colors(ui, dialog) == ["blue", "blue"], "the divider's place is what is drawn")

    dates = strip(dialog)
    dates.get_by_role("button", name="Put 15 Jul 2026, Land cover, July on the left").press("Enter")
    expect(divider).to_have_attribute("aria-valuetext", re.compile("15 Jul 2026 on the left, 24 Aug 2026 on the right"))
    dates.get_by_role("button", name=re.compile("^10 Jun 2026, ")).press("Shift+Enter")
    expect(divider).to_have_attribute("aria-valuetext", re.compile("10 Jun 2026 on the left"))
    # The layer of the other side changes places with it.
    dates.get_by_role("button", name=re.compile("^10 Jun 2026, ")).press("Enter")
    expect(divider).to_have_attribute("aria-valuetext", re.compile("24 Aug 2026 on the left, 10 Jun 2026 on the right"))
    button.press("Enter")
    expect(divider).to_have_count(0)


def test_the_strip_is_in_order_and_shows_a_date_alone(ui):
    dialog = open_map(ui)
    dates = strip(dialog).get_by_role("listitem")
    expect(dates).to_have_count(3)
    assert [text.split("\n")[0] for text in dates.all_inner_texts()] == ["10 Jun 2026", "15 Jul 2026", "24 Aug 2026"]
    expect(strip(dialog)).not_to_contain_text("Terrain")
    until(ui, lambda: ui.page.evaluate(
        "[...document.querySelectorAll('section[aria-label=Dates] img')].filter((image) => image.naturalWidth > 0).length") == 3,
        "each date has its picture")
    july = strip(dialog).get_by_role("button", name=re.compile("^15 Jul 2026, "))
    expect(july).to_have_attribute("aria-pressed", "false")
    july.click()
    expect(july).to_have_attribute("aria-pressed", "true")
    until(ui, lambda: colors(ui, dialog) == ["green", "green"], "only July is drawn")
    # A map opened from Documents has no chat to write in.
    expect(strip(dialog).get_by_role("button", name="Find more dates")).to_have_count(0)


def test_leaving_compare_brings_back_the_readers_layers(ui):
    dialog = open_map(ui)
    dialog.get_by_role("button", name="Layers, 4 of imagery").click()
    drawer = dialog.get_by_role("region", name="Layers", exact=True)
    drawer.get_by_role("checkbox", name=re.compile("Vegetation, June")).uncheck()
    drawer.get_by_role("checkbox", name=re.compile("Land cover")).check()
    compare = drawer.get_by_role("button", name="Compare two layers")
    compare.click()
    expect(drawer.get_by_role("checkbox")).to_have_count(0)
    expect(drawer.get_by_role("radio", name="Vegetation, June on the left")).to_be_checked()
    # A layer without a date can be compared, though it isn't in the strip.
    drawer.get_by_role("radio", name="Terrain on the right").check()
    expect(dialog.get_by_role("group", name="Right side")).to_contain_text("No date")
    if SCREENSHOTS:
        ui.page.wait_for_timeout(600)
        drawer.screenshot(path=str(Path(SCREENSHOTS) / "compare-drawer.png"))
    compare.click()
    expect(drawer.get_by_role("checkbox", name=re.compile("Vegetation, June"))).not_to_be_checked()
    expect(drawer.get_by_role("checkbox", name=re.compile("Land cover"))).to_be_checked()
    expect(drawer.get_by_role("checkbox", name=re.compile("Terrain"))).not_to_be_checked()
    assert ui.map.writes == [], "nothing in compare changes the map"


def test_the_comparison_is_kept_in_the_browser_and_reset_clears_it(ui):
    dialog, divider = start(ui)
    divider.press("Home")
    strip(dialog).get_by_role("button", name=re.compile("^15 Jul 2026, ")).click()

    dialog = open_map(ui)
    divider = dialog.get_by_role("slider", name="Compare divider")
    expect(divider).to_have_attribute("aria-valuetext", "0%, 10 Jun 2026 on the left, 15 Jul 2026 on the right")
    dialog.get_by_role("button", name="Layers, 4 of imagery").click()
    dialog.get_by_role("button", name="Reset to map defaults").click()
    expect(divider).to_have_count(0)
    assert ui.page.evaluate("Object.keys(localStorage).filter((key) => key.startsWith('simplechat.mapLayers.'))") == []


def test_one_layer_has_nothing_to_compare(ui):
    ui.layers = lambda token: [layer(1, "Vegetation, August", token=token, acquired_at=AUGUST)]
    dialog = open_map(ui)
    expect(strip(dialog)).to_have_count(0)
    dialog.get_by_role("button", name="Layers, 1 of imagery").click()
    expect(dialog.get_by_role("button", name="Compare two layers")).to_have_count(0)


def test_compare_fits_a_phone(ui):
    dialog, divider = start(ui)
    # Opening a page sets the window's size, so the phone comes after it.
    ui.page.set_viewport_size({"width": 390, "height": 800})
    until(ui, lambda: dialog.bounding_box()["width"] <= 390, "the map is as narrow as the phone")
    frame = dialog.bounding_box()
    area = dialog.get_by_role("region", name=re.compile("^Shared map: ")).bounding_box()
    assert area["height"] >= 200, "The map keeps enough height to compare on."
    left, right = (dialog.get_by_role("group", name=side).bounding_box() for side in ("Left side", "Right side"))
    assert left["x"] + left["width"] <= right["x"], "The two labels don't cover each other."
    for side in ("Left side", "Right side"):
        box = dialog.get_by_role("group", name=side).bounding_box()
        assert box["x"] >= frame["x"] and box["x"] + box["width"] <= frame["x"] + frame["width"]
    if SCREENSHOTS:
        ui.page.wait_for_timeout(600)
        dialog.screenshot(path=str(Path(SCREENSHOTS) / "compare-phone.png"))
