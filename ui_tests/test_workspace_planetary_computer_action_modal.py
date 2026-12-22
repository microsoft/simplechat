# test_workspace_planetary_computer_action_modal.py
"""
UI test for the Planetary Computer action: its modal section and the scene list in chat.
Version: 1.0.348
Implemented in: 1.0.348

This test ensures users can create an action for the public catalog with no credentials, that the
GeoCatalog choice shows its address field and is not offered outside a global action, and that a
scene list draws its stored full result as text. The scene list test needs no running application.
"""

import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect


BASE_URL = os.getenv("SIMPLECHAT_UI_BASE_URL", "").rstrip("/")
STORAGE_STATE = os.getenv("SIMPLECHAT_UI_STORAGE_STATE", "")
SKIP_RESPONSE_CODES = {401, 403, 404}
CHAT_JS = Path(__file__).resolve().parents[1] / "application" / "single_app" / "static" / "js" / "chat"
TYPES = [{"type": "planetary_computer", "class": "PlanetaryComputerPlugin", "display": "Planetary Computer",
          "description": "Search imagery."}]


def _require_ui_env():
    if not BASE_URL:
        pytest.skip("Set SIMPLECHAT_UI_BASE_URL to run this UI test.")
    if not STORAGE_STATE or not Path(STORAGE_STATE).exists():
        pytest.skip("Set SIMPLECHAT_UI_STORAGE_STATE to a valid authenticated Playwright storage state file.")


@pytest.mark.ui
def test_workspace_planetary_computer_action_modal(playwright):
    """An action for the public catalog is created with no credentials."""
    _require_ui_env()
    saved_payloads = []
    browser = playwright.chromium.launch()
    context = browser.new_context(storage_state=STORAGE_STATE, viewport={"width": 1440, "height": 900})
    page = context.new_page()

    def handle_plugins(route):
        if route.request.method == "GET":
            route.fulfill(status=200, content_type="application/json", body="[]")
            return
        saved_payloads.append(json.loads(route.request.post_data or "[]"))
        route.fulfill(status=200, content_type="application/json", body='{"success": true}')

    page.route("**/api/user/plugins", handle_plugins)
    # The type is off by default, so the list of types is given here.
    page.route("**/api/user/plugins/types", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(TYPES),
    ))
    page.route("**/api/plugins/validate", lambda route: route.fulfill(
        status=200, content_type="application/json", body='{"valid": true, "errors": [], "warnings": []}',
    ))
    try:
        response = page.goto(f"{BASE_URL}/workspace", wait_until="networkidle")
        assert response is not None, "Expected a navigation response when loading /workspace."
        if response.status in SKIP_RESPONSE_CODES:
            pytest.skip(f"Workspace page unavailable in this environment (HTTP {response.status}).")
        if page.locator("#plugins-tab-btn").count() == 0:
            pytest.skip("Workspace actions are not enabled in this environment.")
        page.locator("#plugins-tab-btn").click()
        if page.locator("#create-plugin-btn").count() == 0:
            pytest.skip("Workspace action creation is not available in this environment.")
        page.locator("#create-plugin-btn").click()

        modal = page.locator("#plugin-modal")
        page.locator('.action-type-card[data-type="planetary_computer"]').click()
        modal.get_by_role("button", name="Next").click()
        page.locator("#plugin-display-name").fill("Imagery Search")
        modal.get_by_role("button", name="Next").click()

        expect(page.locator("#step-3-title")).to_have_text("Planetary Computer Configuration")
        expect(page.locator("#planetary-computer-config-section")).to_be_visible()
        expect(page.locator("#generic-config-section")).to_be_hidden()
        expect(page.locator("#planetary-computer-geocatalog-group")).to_be_hidden()
        expect(page.locator('#planetary-computer-source option[value="geocatalog"]')).to_be_disabled()
        page.locator("#planetary-computer-collections").fill("sentinel-2-l2a")
        page.locator("#plugin-modal-skip").click()

        expect(page.locator("#summary-plugin-database-type")).to_have_text("Planetary Computer data catalog")
        expect(page.locator("#summary-plugin-auth")).to_have_text("None")
        modal.get_by_role("button", name="Save Action").click()
        expect(modal).to_be_hidden()

        saved = saved_payloads[0][0]
        assert saved["type"] == "planetary_computer" and saved["auth"] == {"type": "NoAuth"}
        assert saved["endpoint"] == "https://planetarycomputer.microsoft.com"
        assert saved["additionalFields"]["catalog_source"] == "public_catalog"
        assert saved["additionalFields"]["allowed_collections"] == ["sentinel-2-l2a"]
    finally:
        context.close()
        browser.close()


@pytest.mark.ui
def test_a_scene_list_is_drawn_from_its_stored_result_as_text(playwright):
    """The message keeps the first rows; the card shows the stored list, with catalog text as text."""
    marked_up = "<img src=x onerror=window.injected=1>"
    scenes = [
        {"item_id": f"SCENE_{index}", "acquired_at": "2026-08-24T18:59:11Z", "cloud_cover": 5.9,
         "bbox": [-123.0, 46.86, -121.53, 47.85]}
        for index in range(7)
    ]
    result = {
        "success": True, "render_type": "imagery_search_results", "collection_title": marked_up,
        "licence": "CC-BY-4.0", "providers": ["ESA"], "scenes": scenes, "more_available": True,
    }
    message = {
        "function_name": "search_scenes", "artifact_id": "artifact-1",
        "function_result": {**result, "scenes": [*scenes[:5], {"remaining_items": 2}]},
    }
    html = """<!doctype html><div id="message"><div class="inline-visualizations-container d-none"></div></div>
<script type="module">
import { renderSceneResults } from '/chat/chat-scene-results.js';
await renderSceneResults(document.getElementById('message'), [window.message, window.message], 'conversation-1');
window.done = true;
</script>"""

    def serve(route):
        path = route.request.url.split("simplechat.test", 1)[-1]
        if path == "/":
            route.fulfill(content_type="text/html", body=html)
        elif path == "/chat/chat-scene-results.js":
            route.fulfill(content_type="text/javascript", body=(CHAT_JS / "chat-scene-results.js").read_text("utf-8"))
        elif path == "/chat/chat-citations.js":
            route.fulfill(content_type="text/javascript", body=(
                "export async function fetchAgentCitationArtifact() { return window.stored; }"
            ))
        else:
            route.abort()

    browser = playwright.chromium.launch()
    page = browser.new_page()
    try:
        page.route("**/*", serve)
        page.add_init_script(
            f"window.message = {json.dumps(message)}; window.stored = {json.dumps({'function_result': result})};"
        )
        page.goto("http://simplechat.test/")
        page.wait_for_function("window.done === true")
        card = page.locator(".scene-results-card")
        expect(card).to_have_count(1)
        expect(card.locator("tbody tr")).to_have_count(7)
        expect(card).to_contain_text("7 scenes, more in the catalog")
        expect(card).to_contain_text(marked_up)
        expect(card.locator("tbody tr").first).to_contain_text("6%")
        assert card.locator("img, a").count() == 0
        assert page.evaluate("window.injected") is None
    finally:
        browser.close()
