#!/usr/bin/env python3
# test_classic_admin_save_keeps_v2_settings.py
"""
Functional test for V2-only admin settings surviving a save of the classic admin page.
Version: 1.0.487
Implemented in: 1.0.487

This test ensures that posting the classic Admin Settings form, which has no fields for the map, imagery, lookup,
saved-item and per-type upload settings, leaves every one of them as an administrator stored it in V2. The real
route and the real settings writer run; only the settings document's container and the sign-in are stand-ins.
"""

import copy
import re
import sys
from pathlib import Path

import pytest
from azure.cosmos import exceptions
from azure.cosmos._cosmos_responses import CosmosDict
from flask import Blueprint, Flask

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path[:0] = [str(APP), str(ROOT / "functional_tests")]

import admin_settings_fields  # noqa: E402
import functions_settings  # noqa: E402
import route_frontend_admin_settings as admin_route  # noqa: E402
from test_support.templates import read_admin_settings_template  # noqa: E402

# Before 1.0.487 the classic save wrote these from its own fields, so without the fields it would reset them.
STORED = {
    "enable_geospatial_action": True,
    "enable_planetary_computer_action": True,
    "enable_map_raster_layers": True,
    "enable_map_ask_ai": True,
    "enable_map_restore": True,
    "enable_azure_maps_lookups": True,
    "enable_geotiff_processing": True,
    "geospatial_max_vertices": 12_345,
    "geospatial_max_features_returned": 123,
    "planetary_computer_max_scenes_per_search": 7,
    "map_layer_tile_limit_per_user": 4_321,
    "map_layer_tile_limit_window_seconds": 77,
}
# These kept their value when a form left them out, and still have to.
ALSO_STORED = {
    "azure_maps_lookup_limit_per_user": 11,
    "azure_maps_lookup_limit_per_conversation": 9,
    "azure_maps_lookup_limit_window_seconds": 70,
    "artifact_revision_limit": 42,
    "upload_limit_extraction_mb": 101,
    "upload_limit_picture_mb": 31,
    "upload_limit_tabular_mb": 102,
    "upload_limit_audio_mb": 103,
    "upload_limit_video_mb": 104,
    "upload_limit_geospatial_mb": 55,
    "upload_limit_raster_mb": 105,
}
V2_SETTINGS = {**STORED, **ALSO_STORED}


class SettingsContainer:
    """The settings container, holding the one document."""

    def __init__(self, document):
        self.writes = 0
        self.document = {**document, "_etag": "0"}

    def read_item(self, item, partition_key, **_options):
        return CosmosDict(copy.deepcopy(self.document), response_headers={})

    def upsert_item(self, body, **_options):
        self.writes += 1
        self.document = {**copy.deepcopy(dict(body)), "_etag": str(self.writes)}
        return CosmosDict(copy.deepcopy(self.document), response_headers={})

    def replace_item(self, item, body, *, etag=None, **_options):
        if etag is not None and etag != self.document["_etag"]:
            raise exceptions.CosmosAccessConditionFailedError(status_code=412, message="Settings changed")
        return self.upsert_item(body)


@pytest.fixture
def classic_admin(monkeypatch):
    container = SettingsContainer({"id": "app_settings"})
    monkeypatch.setattr(functions_settings, "cosmos_settings_container", container)
    defaults = functions_settings.get_settings()
    container.document = {**copy.deepcopy(dict(defaults)), **V2_SETTINGS, "id": "app_settings", "_etag": "0"}

    app = Flask(__name__)
    app.secret_key = "test"
    blueprint = Blueprint("frontend_admin_settings", __name__)
    admin_route.register_route_frontend_admin_settings(blueprint)
    app.register_blueprint(blueprint)
    client = app.test_client()
    with client.session_transaction() as session:
        session["user"] = {"oid": "admin", "preferred_username": "admin@example.test", "roles": ["Admin"]}
    return client, container


def messages(client):
    with client.session_transaction() as session:
        return session.pop("_flashes", [])


def test_a_classic_save_leaves_every_v2_only_setting_as_stored(classic_admin):
    client, container = classic_admin
    # Loading the page brings the stored document up to date first, and the form carries that version back.
    loaded = functions_settings.get_settings()
    assert {key: loaded.get(key) for key in V2_SETTINGS} == V2_SETTINGS
    response = client.post("/admin/settings", data={
        "admin_settings_etag": container.document["_etag"], "app_title": "Renamed in classic", "max_file_size_mb": "321",
    })
    assert response.status_code == 302
    assert ("success", "Admin settings updated successfully.") in messages(client)
    assert container.document["app_title"] == "Renamed in classic", "the save itself has to have happened"
    assert container.document["max_file_size_mb"] == 321
    assert {key: container.document.get(key) for key in V2_SETTINGS} == V2_SETTINGS


@pytest.mark.parametrize("key", sorted(V2_SETTINGS))
def test_the_classic_page_has_no_control_and_the_reason_is_recorded(key):
    assert key in admin_settings_fields.V2_ONLY_FIELDS
    assert not re.search(rf'name="{key}"', read_admin_settings_template())
    assert admin_settings_fields.get_field_definition(key), "the modern page still offers it"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
