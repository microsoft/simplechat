# test_workspace_geospatial_action_modal.py
"""
UI test for the Geospatial action in the classic Add Action wizard.
Version: 1.0.386
Implemented in: 1.0.386

This test ensures the wizard shows that there is nothing to configure, asks for no address or sign-in,
and saves the action's fixed manifest, for a new action and for one that is opened again. It runs the
real modal and its module on a local static server, with no running application.
"""

import json
import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "ui_tests"), str(ROOT / "ui_tests" / "fixtures")]

from ui_tests.test_agent_delegation_classic import (  # noqa: E402
    _load_plugin_modal_page, _show_plugin_modal, plugin_modal_page,  # noqa: F401
)

TYPES = [{"type": "geospatial", "class": "GeospatialPlugin", "display": "Geospatial",
          "description": "Compute distances, areas, buffers and overlaps."}]


@pytest.mark.ui
def test_a_geospatial_action_has_nothing_to_configure(plugin_modal_page):  # noqa: F811
    page = plugin_modal_page
    page.set_viewport_size({"width": 1280, "height": 900})
    page.route("**/api/user/plugins/types", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(TYPES),
    ))
    _load_plugin_modal_page(page)
    _show_plugin_modal(page)
    modal = page.locator("#plugin-modal")
    page.locator('.action-type-card[data-type="geospatial"]').click()
    modal.get_by_role("button", name="Next").click()
    page.locator("#plugin-display-name").fill("Site Measurements")
    modal.get_by_role("button", name="Next").click()

    expect(page.locator("#step-3-title")).to_have_text("Geospatial Configuration")
    expect(page.locator("#geospatial-config-section")).to_contain_text("nothing to configure and no sign-in")
    expect(page.locator("#generic-config-section")).to_be_hidden()
    expect(modal.locator("#geospatial-config-section input, #geospatial-config-section select")).to_have_count(0)

    page.locator("#plugin-modal-skip").click()
    expect(page.locator("#summary-plugin-database-type")).to_have_text("Built-in SimpleChat action")
    expect(page.locator("#summary-plugin-auth")).to_have_text("None")
    saved = page.evaluate("() => window.pluginModalStepper.getFormData()")
    assert saved["type"] == "geospatial"
    assert saved["endpoint"] == "internal://geospatial" and saved["auth"] == {"type": "NoAuth"}
    assert saved["additionalFields"] == {}

    _show_plugin_modal(page, {**saved, "id": "geo-1", "displayName": "Site Measurements"})
    again = page.evaluate("() => window.pluginModalStepper.getFormData()")
    assert (again["type"], again["endpoint"], again["auth"]) == (saved["type"], saved["endpoint"], saved["auth"])
