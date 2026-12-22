#!/usr/bin/env python3
# test_azure_maps_managed_identity.py
"""
Functional test for managed identity sign-in on the Azure Maps action.
Version: 1.0.347
Implemented in: 1.0.347

This test ensures that an Azure Maps action can sign in with SimpleChat's managed identity for tiles,
lookups and Test connection without storing a key, that the identity's token goes only to Azure Maps'
own hosts, that saved actions and tile links with a key keep working, and that a key goes in a header
and never in a URL.
"""

import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import pytest
from flask import Flask

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "application" / "single_app"
sys.path.insert(0, str(ROOT / "functional_tests"))
sys.path.insert(0, str(APP_DIR))

from test_azure_maps_location_services import Upstream, app_modules, geocoded, places  # noqa: E402

CLIENT_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"
KEY = "maps-secret-key"


class Credential:
    def __init__(self, error=None):
        self.error, self.calls = error, []

    def get_token(self, scope):
        self.calls.append(scope)
        if self.error:
            raise self.error
        return SimpleNamespace(token="identity-token", expires_on=4102444800)


def manifest(**overrides):
    return {
        "name": "maps", "type": "azure_maps_openlayers", "endpoint": "https://atlas.microsoft.com",
        "auth": {"type": "identity", "identity": "managed_identity"},
        "additionalFields": {"map_source": "azure_maps", "azure_maps_client_id": CLIENT_ID, "lookup_groups": {"place_lookup": True}},
        **overrides,
    }


@pytest.fixture()
def maps():
    with app_modules() as state:
        state.maps = importlib.import_module("functions_azure_maps")
        state.credential = Credential()
        state.maps._IDENTITY_TOKENS = state.maps._IdentityTokens(state.credential)
        yield state


def test_tiles_and_lookups_use_the_identity_and_store_no_key(maps):
    upstream = Upstream(places(geocoded("1 Main St", -1, 2)))
    maps.services.guarded_probe_request = upstream.direct
    plugin = maps.plugin.AzureMapsOpenLayersPlugin(manifest())
    assert plugin.find_place("1 Main St")["success"] is True and plugin.find_place("again")["success"] is True
    expected = {"Authorization": "Bearer identity-token", "x-ms-client-id": CLIENT_ID}
    assert expected.items() <= upstream.calls[0].headers.items() and "subscription-key" not in upstream.calls[0].headers
    assert maps.credential.calls == ["https://atlas.microsoft.com/.default"], "the token is reused until it is close to expiring"

    drawn = plugin.create_map_visualization("Map", locations_json='[{"longitude": 1, "latitude": 2}]')
    token = parse_qs(urlparse(drawn["map_payload"]["tile_url_template"]).query)["token"][0]
    decoded = maps.maps.decode_tile_proxy_token(token)
    assert decoded["client_id"] == CLIENT_ID and "subscription_key" not in decoded
    assert maps.maps.build_sign_in_headers(decoded) == expected
    refreshed = maps.maps.decode_tile_proxy_token(maps.maps.refresh_tile_proxy_token(token))
    assert refreshed["client_id"] == CLIENT_ID


def test_the_identitys_token_goes_only_to_azure_maps(maps):
    hosts = (
        "https://evil.example", "https://atlas.microsoft.com.evil.example", "http://atlas.microsoft.com",
        "https://atlas.microsoft.com@evil.example", "https://atlas.microsoft.com:8443", "https://atlas.microsoft.com/other",
    )
    upstream = Upstream({})
    maps.services.guarded_probe_request = upstream.direct
    for endpoint in hosts:
        plugin = maps.plugin.AzureMapsOpenLayersPlugin(manifest(endpoint=endpoint))
        assert plugin.find_place("x")["error_type"] == "lookup_auth_failed", endpoint
        assert plugin.create_map_visualization("Map", locations_json='[{"longitude": 1, "latitude": 2}]')["success"] is False
        # A tile link never carries another host either, with either sign-in.
        token = maps.maps.create_tile_proxy_token({"subscription_key": KEY, "endpoint": endpoint})
        assert "endpoint" not in maps.maps.decode_tile_proxy_token(token)
    assert upstream.calls == [] and maps.credential.calls == []
    government = maps.maps.get_azure_maps_sign_in(manifest(endpoint="https://atlas.azure.us/"))
    assert maps.maps.decode_tile_proxy_token(maps.maps.create_tile_proxy_token(government))["endpoint"] == "https://atlas.azure.us"


def test_an_identity_that_cannot_sign_in_says_so(maps):
    from azure.core.exceptions import ClientAuthenticationError

    maps.maps._IDENTITY_TOKENS = maps.maps._IdentityTokens(Credential(ClientAuthenticationError("tenant detail")))
    result = maps.plugin.AzureMapsOpenLayersPlugin(manifest()).find_place("x")
    assert result["error_type"] == "lookup_auth_failed" and "tenant detail" not in json.dumps([result, maps.logs])
    fields = {"map_source": "azure_maps", "azure_maps_client_id": "not-a-guid", "lookup_groups": {"place_lookup": True}}
    result = maps.plugin.AzureMapsOpenLayersPlugin(manifest(additionalFields=fields)).find_place("x")
    assert "client ID" in result["error"]


def test_tile_links_saved_with_a_key_still_work(maps):
    from datetime import datetime, timedelta, timezone

    old = maps.maps._build_fernet_cipher().encrypt(json.dumps({
        "subscription_key": KEY, "expires_at": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),
    }).encode()).decode()
    decoded = maps.maps.decode_tile_proxy_token(maps.maps.refresh_tile_proxy_token(old))
    assert decoded["subscription_key"] == KEY and maps.maps.build_sign_in_headers(decoded) == {"subscription-key": KEY}


def test_saving_keeps_the_chosen_sign_in(maps):
    source = (APP_DIR / "route_backend_plugins.py").read_text(encoding="utf-8")
    start = source.index("    elif plugin_type == AZURE_MAPS_PLUGIN_TYPE:\n")
    branch = source[start:source.index("    elif plugin_type == BLOB_STORAGE_PLUGIN_TYPE:", start)].replace("    elif", "    if", 1)
    scope = dict(vars(maps.maps))
    exec("def apply(plugin_payload, plugin_type=AZURE_MAPS_PLUGIN_TYPE):\n" + branch + "    return plugin_payload\n", scope)

    saved = scope["apply"](manifest(auth={"type": "identity", "key": KEY}, additionalFields={"azure_maps_client_id": f" {CLIENT_ID.upper()} "}))
    assert saved["auth"] == {"type": "identity", "identity": "managed_identity"} and saved["additionalFields"]["azure_maps_client_id"] == CLIENT_ID
    keyed = scope["apply"](manifest(auth={"type": "key", "key": KEY}))
    assert keyed["auth"] == {"type": "key", "key": KEY} and "azure_maps_client_id" not in keyed["additionalFields"]
    shared = scope["apply"](manifest(additionalFields={"map_source": "shared_map_server"}))
    assert shared["auth"] == {"type": "key", "key": ""}

    checker = (APP_DIR / "semantic_kernel_plugins" / "plugin_health_checker.py").read_text(encoding="utf-8")
    start = checker.index("        elif plugin_type == AZURE_MAPS_PLUGIN_TYPE:\n")
    branch = checker[start:checker.index("        return len(errors) == 0, errors", start)].replace("        elif", "        if", 1)
    scope["SettingError"] = lambda message, setting: setting
    exec("def check(manifest, plugin_type=AZURE_MAPS_PLUGIN_TYPE):\n    if True:\n        errors = []\n" + branch + "        return errors\n", scope)
    check = scope["check"]
    assert [check(item) for item in (saved, keyed, shared)] == [[], [], []]
    assert check(manifest(additionalFields={"azure_maps_client_id": "x"})) == ["additionalFields.azure_maps_client_id"]
    assert check(manifest(endpoint="https://evil.example")) == ["endpoint"]
    assert check(manifest(auth={"type": "key", "key": ""})) == ["auth.key"]
    assert check(manifest(auth={"type": "user"})) == ["auth.type"]


def test_test_connection_signs_in_the_same_way(maps):
    tester = importlib.import_module("functions_action_connection_tests")
    image = SimpleNamespace(status_code=200, headers={"Content-Type": "image/png"})
    with patch.object(tester, "guarded_probe_request", return_value=image) as probe:
        result = tester.test_azure_maps_connection(manifest(endpoint="https://atlas.azure.us"))
        assert result["success"] is True and "managed identity" in result["message"], result
        assert probe.call_args.args[1] == "https://atlas.azure.us/map/tile"
        assert probe.call_args.kwargs["headers"]["x-ms-client-id"] == CLIENT_ID
    with patch.object(tester, "guarded_probe_request", return_value=SimpleNamespace(status_code=403, headers={})):
        assert "Azure Maps Data Reader" in tester.test_azure_maps_connection(manifest())["error"]
    sys.modules.pop("functions_action_connection_tests", None)


def test_the_tile_route_signs_in_without_a_key_in_the_url(maps):
    source = (APP_DIR / "route_frontend_conversations.py").read_text(encoding="utf-8")
    start = source.index("    def get_azure_maps_tile():")
    body = source[start:source.index("    @bp.route('/api/message/<message_id>/metadata'", start)]
    app, sent = Flask(__name__), []
    import logging
    import re
    import textwrap

    import requests
    from flask import Response, jsonify, request

    def get(url, **options):
        sent.append((url, options))
        return SimpleNamespace(content=b"tile", status_code=200, headers={"Content-Type": "image/png"})

    scope = {
        **vars(maps.maps), "re": re, "logging": logging, "request": request, "jsonify": jsonify, "Response": Response,
        "requests": SimpleNamespace(get=get, RequestException=requests.RequestException),
    }
    exec(textwrap.dedent(body), scope)
    for sign_in, header in (
        ({"client_id": CLIENT_ID, "endpoint": "https://atlas.azure.us"}, "x-ms-client-id"), ({"subscription_key": KEY}, "subscription-key"),
    ):
        token = maps.maps.create_tile_proxy_token(sign_in)
        with app.test_request_context("/api/azure-maps/tile", query_string={"token": token, "zoom": 1, "x": 0, "y": 0}):
            assert scope["get_azure_maps_tile"]().status_code == 200
        url, options = sent[-1]
        assert url == f"{sign_in.get('endpoint', 'https://atlas.microsoft.com')}/map/tile"
        assert header in options["headers"] and KEY not in json.dumps([url, options["params"]])


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
