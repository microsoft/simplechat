# test_classic_modern_only_actions.py
"""
UI test for the actions that the classic Add Action wizard leaves to the modern UI.
Version: 1.0.487
Implemented in: 1.0.487

This test ensures the wizard doesn't offer the Geospatial and Planetary Computer types and won't open such an
action, and that saving an Azure Maps action again keeps the address, sign-in and lookup choices that only the
modern UI can set. It runs the real modal and its module on a local static server, with no running application.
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

TYPES = [
    {"type": "geospatial", "class": "GeospatialPlugin", "display": "Geospatial", "description": "Distances."},
    {"type": "planetary_computer", "class": "PlanetaryComputerPlugin", "display": "Planetary Computer",
     "description": "Imagery."},
    {"type": "azure_maps_openlayers", "class": "AzureMapsOpenLayersPlugin", "display": "Azure Maps",
     "description": "Maps."},
]
GOVERNMENT = "https://atlas.azure.us"


def saved_action(**changes):
    return {
        "id": "maps-1", "name": "field_map", "displayName": "Field map", "description": "Maps for the field team.",
        "type": "azure_maps_openlayers", "endpoint": GOVERNMENT, "metadata": {},
        "auth": {"type": "key", "key": "stored-key"},
        "additionalFields": {"map_source": "azure_maps", "enable_lookups": True, "lookup_language": "en-US"},
        **changes,
    }


@pytest.fixture
def wizard(plugin_modal_page):  # noqa: F811
    page = plugin_modal_page
    page.set_viewport_size({"width": 1280, "height": 900})
    page.route("**/api/user/plugins/types", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(TYPES),
    ))
    _load_plugin_modal_page(page)
    page.evaluate("() => { window.toasts = []; window.showToast = (message) => { window.toasts.push(message); }; }")
    return page


def open_for_editing(page, action):
    """Open a saved action and walk to its configuration step, as someone does before saving it."""
    _show_plugin_modal(page, action)
    expect(page.locator("#plugin-display-name")).to_have_value("Field map")
    page.locator("#plugin-display-name").fill("Field map, renamed")
    page.locator("#plugin-modal").get_by_role("button", name="Next").click()
    expect(page.locator("#azure-maps-config-section")).to_be_visible()


def walk_to_the_summary(page):
    page.locator("#plugin-modal-skip").click()
    expect(page.locator("#summary-plugin-auth")).to_be_visible()


@pytest.mark.ui
def test_the_wizard_offers_azure_maps_and_not_the_two_modern_types(wizard):
    _show_plugin_modal(wizard)
    expect(wizard.locator('.action-type-card[data-type="azure_maps_openlayers"]')).to_have_count(1)
    expect(wizard.locator('.action-type-card[data-type="geospatial"]')).to_have_count(0)
    expect(wizard.locator('.action-type-card[data-type="planetary_computer"]')).to_have_count(0)


@pytest.mark.ui
@pytest.mark.parametrize("action_type", ["geospatial", "planetary_computer"])
def test_an_action_of_a_modern_type_is_not_opened(wizard, action_type):
    wizard.evaluate(
        "(plugin) => window.pluginModalStepper.showModal(plugin)",
        {"id": "a-1", "name": "measure", "displayName": "Measure", "type": action_type, "auth": {"type": "NoAuth"}},
    )
    assert wizard.evaluate("() => window.toasts") == [
        "This action is set up in the modern UI. Switch to the modern UI to change it.",
    ]
    expect(wizard.locator("#plugin-modal")).to_be_hidden()


@pytest.mark.ui
def test_saving_an_azure_maps_action_again_keeps_the_modern_choices(wizard):
    open_for_editing(wizard, saved_action())
    walk_to_the_summary(wizard)
    saved = wizard.evaluate("() => window.pluginModalStepper.getFormData()")
    assert saved["displayName"] == "Field map, renamed"
    assert saved["endpoint"] == GOVERNMENT
    assert saved["auth"]["type"] == "key" and saved["auth"]["key"] == "stored-key"
    assert saved["additionalFields"] == saved_action()["additionalFields"]


@pytest.mark.ui
def test_a_managed_identity_action_keeps_it_and_is_not_asked_for_a_key(wizard):
    identity = {"type": "identity", "identity": "client-1"}
    open_for_editing(wizard, saved_action(auth=identity))
    expect(wizard.locator("#azure-maps-credentials-card")).to_be_hidden()
    walk_to_the_summary(wizard)
    expect(wizard.locator("#summary-plugin-auth")).to_have_text("Managed Identity")
    saved = wizard.evaluate("() => window.pluginModalStepper.getFormData()")
    assert saved["auth"] == identity
    assert saved["endpoint"] == GOVERNMENT


@pytest.mark.ui
def test_a_new_azure_maps_action_is_unaffected_by_one_opened_before(wizard):
    _show_plugin_modal(wizard, saved_action(auth={"type": "identity", "identity": "client-1"}))
    _show_plugin_modal(wizard)
    wizard.locator('.action-type-card[data-type="azure_maps_openlayers"]').click()
    wizard.locator("#azure-maps-key").evaluate("(field) => { field.value = 'new-key'; }")
    settings = wizard.evaluate("() => window.pluginModalStepper.getAzureMapsConfiguration()")
    assert settings["endpoint"] == "https://atlas.microsoft.com"
    assert settings["auth"] == {"type": "key", "key": "new-key"}
    assert set(settings["additionalFields"]) == {"map_source"}
