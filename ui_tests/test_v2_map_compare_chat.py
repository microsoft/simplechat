# test_v2_map_compare_chat.py
"""
UI test for comparing imagery layers from the V2 chat.
Version: 1.0.471
Implemented in: 1.0.471

This test ensures that a reply that compares two layers opens the map with those two on their sides, that "Find more
dates" writes a request in the message box and sends nothing, and that a map inside an answer opens comparing its two
dates. The real chat page, message list, maps and OpenLayers build run in Chromium. Only HTTP answers are synthetic.

Build and run as test_v2_inline_maps.py.
"""

import os
import re
import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fixtures.map_layers import RAMP, TileRoute, layer  # noqa: E402
from fixtures.shared_map_history import MAP_ID, MAP_TITLE, SharedMapHistoryServer  # noqa: E402
from test_v2_inline_map_layers import OUTPUT_ONLY, LayersApi, imagery_map  # noqa: E402
from test_v2_inline_maps import (  # noqa: E402,F401
    OPENLAYERS,
    ORIGIN,
    assistant,
    connect_options,
    editor_assets,
    editor_browser,
    map_card,
    mount_messages,
)
from test_v2_new_chat_reset import BUSY, NewChatApi, mount  # noqa: E402

pytestmark = pytest.mark.ui
SCREENSHOTS = os.environ.get("SIMPLECHAT_DOC_SCREENSHOTS", "")
JUNE, JULY, AUGUST = "2026-06-10T18:59:11Z", "2026-07-15T18:59:11Z", "2026-08-24T18:59:11Z"
LAYERS = [
    layer(1, "Vegetation, August", legend=RAMP, acquired_at=AUGUST),
    layer(2, "Vegetation, June", legend=RAMP, acquired_at=JUNE),
    layer(3, "Vegetation, July", legend=RAMP, acquired_at=JULY, visible=False),
]


class ChatMapApi(NewChatApi):
    def __init__(self, assets, can_write=True):
        super().__init__(assets)
        self.can_write = can_write
        self.map = SharedMapHistoryServer()
        self.tiles = TileRoute()
        comparison = {
            "tool_name": "Compare", "function_name": "compare_map_layers", "plugin_name": "AzureMapsOpenLayersPlugin", "success": True,
            "function_result": {
                "success": True, "render_type": "shared_map_change", "compare": {"left": "L-0003", "right": "L-0001"},
                "shared_map": {"map_id": MAP_ID, "title": MAP_TITLE, "action": "compare_layers", "version": 4, "labels": ["Vegetation, July", "Vegetation, August"]},
            },
        }
        self.messages = {BUSY: [{**assistant("reply-1", [comparison], "July is on the left."), "conversation_id": BUSY}]}

    def handle(self, route):
        url = route.request.url
        path = url.split("?")[0].removeprefix(ORIGIN)
        tile = self.tiles.answer(url)
        if tile:
            return route.fulfill(body=tile[1], content_type="image/webp")
        if path.startswith("/vendor/openlayers-10.6.1/"):
            return route.fulfill(path=str(OPENLAYERS / path.rsplit("/", 1)[-1]))
        if path == f"/api/conversations/{BUSY}/shared-maps":
            return route.fulfill(json={"enabled": True, "can_write": self.can_write, "items": [
                {"map_id": MAP_ID, "title": MAP_TITLE, "version": 4, "counts": {"active": 2}, "updated_at": "2026-12-20T10:04:00Z"},
            ]})
        if path == f"/api/shared-maps/{MAP_ID}/events":
            return route.fulfill(body=": open\n\n", content_type="text/event-stream")
        if re.fullmatch(r"/api/message/[^/]+/metadata", path):
            return route.fulfill(json={"message_details": {}})
        answer = self.map.answer(route.request.method, url)
        if answer is None:
            return super().handle(route)
        if isinstance(answer[1], bytes):
            return route.fulfill(body=answer[1], content_type="image/png")
        body = {**answer[1], "basemaps": ["microsoft.base.road"], "layers": LAYERS} if path.endswith("/snapshot") else answer[1]
        body.get("access", {})["can_write"] = self.can_write
        return route.fulfill(status=answer[0], json=body)


def chat_page(editor_browser, editor_assets, can_write):
    context = editor_browser.new_context(viewport={"width": 1500, "height": 950})
    page = context.new_page()
    api = ChatMapApi(editor_assets, can_write)
    page.route("**/*", api.handle)
    page.on("pageerror", lambda error: api.errors.append(str(error)))
    mount(page, api, orchestration=False)
    page.evaluate("""() => window.OrchHarness.stores.bootstrap.useBootstrapStore.setState((state) => ({
        data: {...state.data, features: {...state.data.features, enable_shared_map_server: true}},
    }))""")
    return page, api, context


@pytest.fixture
def chat(editor_browser, editor_assets):
    page, api, context = chat_page(editor_browser, editor_assets, True)
    yield page, api
    context.close()
    assert api.errors == []


def test_a_reply_opens_its_comparison_and_dates_are_asked_for_in_the_chat(chat):
    page, api = chat
    page.get_by_role("button", name="Open comparison").click()
    divider = page.get_by_role("slider", name="Compare divider")
    expect(divider).to_have_attribute("aria-valuetext", "50%, 15 Jul 2026 on the left, 24 Aug 2026 on the right")
    dates = page.get_by_role("region", name="Dates", exact=True)
    expect(dates.get_by_role("listitem")).to_have_count(3)
    assert page.evaluate("Object.keys(localStorage).filter((key) => key.startsWith('simplechat.mapLayers.'))") == [], \
        "what a reply opened isn't the reader's own choice until they change it"
    if SCREENSHOTS:
        page.wait_for_timeout(700)
        page.screenshot(path=str(Path(SCREENSHOTS) / "compare-chat.png"))

    dates.get_by_role("button", name="Compare", exact=True).click()
    expect(divider).to_have_count(0)
    page.get_by_role("button", name="Open comparison").click()
    expect(divider).to_have_count(1)

    sent = len([request for request in api.requests if request[0] == "POST"])
    dates.get_by_role("button", name="Find more dates").click()
    box = page.get_by_role("textbox", name=re.compile("message", re.I)).first
    expect(box).to_contain_text(f'Find more dates of the imagery on the map "{MAP_TITLE}"')
    expect(box).to_be_focused()
    assert len([request for request in api.requests if request[0] == "POST"]) == sent, "nothing is sent for the reader"


def test_someone_who_can_only_view_is_not_offered_more_dates(editor_browser, editor_assets):
    page, api, context = chat_page(editor_browser, editor_assets, False)
    page.get_by_role("button", name="Open comparison").click()
    dates = page.get_by_role("region", name="Dates", exact=True)
    expect(dates.get_by_role("button", name="Compare", exact=True)).to_have_attribute("aria-pressed", "true")
    expect(dates.get_by_role("button", name="Find more dates")).to_have_count(0)
    context.close()
    assert api.errors == []


def test_a_map_in_an_answer_opens_comparing_its_two_dates(editor_browser, editor_assets):
    context = editor_browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    api = LayersApi(editor_assets)
    page.on("pageerror", lambda error: api.errors.append(str(error)))
    page.route("**/*", api.handle)
    citation = imagery_map("first")
    citation["function_result"]["map_payload"]["layers"] = [
        {**{name: value for name, value in item.items() if name not in OUTPUT_ONLY}, "order": None} for item in LAYERS[:2]
    ]
    mount_messages(page, api, [assistant("reply-1", [citation])])
    card = map_card(page, "Harbor vegetation")
    divider = card.get_by_role("slider", name="Compare divider")
    expect(divider).to_have_attribute("aria-valuetext", "50%, 10 Jun 2026 on the left, 24 Aug 2026 on the right")
    # The card has the divider and no strip of dates.
    expect(card.get_by_role("region", name="Dates", exact=True)).to_have_count(0)
    if SCREENSHOTS:
        page.wait_for_timeout(700)
        card.screenshot(path=str(Path(SCREENSHOTS) / "compare-inline.png"))
    divider.press("End")
    expect(divider).to_have_attribute("aria-valuenow", "100")
    divider.press("Home")
    expect(divider).to_have_attribute("aria-valuenow", "0")
    card.get_by_role("button", name="Layers, 2 on this map").click()
    card.get_by_role("button", name="Compare two layers").click()
    expect(divider).to_have_count(0)
    context.close()
    assert api.errors == [] and api.unexpected == []
