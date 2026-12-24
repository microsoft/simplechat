#!/usr/bin/env python3
# test_planetary_computer_plugin.py
"""
Functional test for the Planetary Computer action's catalog reads and render presets.
Version: 1.0.468
Implemented in: 1.0.364

This test ensures that the action builds the right request for each function, reads only its own
catalog's host, refuses what it cannot check, caps what it returns, and never returns or logs an
address, a token, a tiler parameter or the area a person searched. Catalog replies are trimmed
recordings of the public catalog; the GeoCatalog's follow its published reference.
"""

import importlib
import json
import sys
import time
import types
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))
sys.path.insert(0, str(ROOT / "functional_tests"))

import functions_planetary_computer as catalog  # noqa: E402
import planetary_computer_settings as rules  # noqa: E402
from test_support.raster_layer_stub import raster_layers_stub  # noqa: E402

RECORDED = json.loads((ROOT / "functional_tests" / "test_support" / "planetary_computer_catalog.json").read_text("utf-8"))
S2, LULC = "sentinel-2-l2a", "io-lulc-annual-v02"
SCENE_ID = RECORDED["item"]["id"]
BOX = "[-122.5, 47.5, -122.2, 47.7]"
GEO_HOST = "https://imagery.abc123.eastus.geocatalog.spatio.azure.com"
TOKEN = "synthetic-geocatalog-token"
RENDER_OPTIONS = [
    {"id": "natural", "name": "Natural colour", "description": "True colour", "type": "raster-tile",
     "options": "assets=image&asset_bidx=image|1,2,3", "minZoom": 9,
     "legend": {"type": "none"}},
    {"id": "roads", "name": "Roads", "type": "vt-line", "vectorOptions": {"sourceLayer": "roads"}},
]


class Response:
    def __init__(self, payload, status=200):
        self.status_code = status
        self._body = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")

    def iter_content(self, chunk_size):
        for start in range(0, len(self._body), chunk_size):
            yield self._body[start:start + chunk_size]

    def close(self):
        pass


class Catalog:
    """Answers as the recorded catalog does, and keeps every request."""

    def __init__(self):
        self.calls, self.replies = [], {}

    def __call__(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def request(self, method, url, **kwargs):
        self.calls.append(SimpleNamespace(method=method, url=url, **kwargs))
        for ending, reply in self.replies.items():
            if url.endswith(ending):
                if isinstance(reply, Exception):
                    raise reply
                return reply if isinstance(reply, Response) else Response(reply)
        if url.endswith("/search"):
            return Response(RECORDED["search"])
        if url.endswith(f"/items/{SCENE_ID}"):
            return Response(RECORDED["item"])
        if url.endswith("/collections"):
            return Response({"collections": RECORDED["collections"], "links": []})
        if url.endswith("/configurations/render-options"):
            return Response(RENDER_OPTIONS)
        if url.endswith("/mosaic/info"):
            return Response(RECORDED["mosaic_info"].get(kwargs["params"]["collection"], {}))
        for collection in RECORDED["collections"]:
            if url.endswith(f"/collections/{collection['id']}"):
                return Response(collection)
        return Response({"code": "NotFoundError"}, 404)


@pytest.fixture
def world(monkeypatch):
    settings = {"enable_planetary_computer_action": True, "planetary_computer_max_scenes_per_search": 50}
    stub = types.ModuleType("functions_settings")
    stub.get_settings = lambda *_args, **_kwargs: settings
    monkeypatch.setitem(sys.modules, "functions_settings", stub)
    monkeypatch.setitem(sys.modules, "functions_raster_layers", raster_layers_stub())
    logger = types.ModuleType("semantic_kernel_plugins.plugin_invocation_logger")
    logger.plugin_function_logger = lambda *_args, **_kwargs: (lambda function: function)
    monkeypatch.setitem(sys.modules, "semantic_kernel_plugins.plugin_invocation_logger", logger)
    monkeypatch.delitem(sys.modules, "semantic_kernel_plugins.planetary_computer_plugin", raising=False)
    module = importlib.import_module("semantic_kernel_plugins.planetary_computer_plugin")
    server, logs = Catalog(), []
    tokens = catalog.TokenSource(SimpleNamespace(
        get_token=lambda scope: SimpleNamespace(token=f"{TOKEN}:{scope}", expires_on=time.time() + 3600),
    ))
    monkeypatch.setattr(catalog, "log_event", lambda message, **kwargs: logs.append((message, kwargs)))
    monkeypatch.setattr(module, "CatalogClient", lambda manifest: catalog.CatalogClient(
        manifest, tokens=tokens, cache=cache, session_factory=server,
    ))
    cache = catalog.CatalogCache()

    def action(endpoint=None, **fields):
        manifest = {"name": "imagery", "type": "planetary_computer", "endpoint": endpoint, "additionalFields": fields}
        return module.PlanetaryComputerPlugin(rules.apply_planetary_computer_defaults(manifest))

    yield SimpleNamespace(action=action, server=server, logs=logs, settings=settings, cache=cache)
    sys.modules.pop("semantic_kernel_plugins.planetary_computer_plugin", None)


def _geocatalog(world, **fields):
    return world.action(endpoint=GEO_HOST, catalog_source="geocatalog", **fields)


def _assert_no_address(result):
    text = json.dumps(result)
    for held in ("http", "blob.core", "sig=", "Bearer", TOKEN, "expression", "colormap", "rescale", "asset_bidx"):
        assert held not in text, held


# --- Requests -----------------------------------------------------------------------------------

def test_search_builds_one_bounded_request(world):
    result = world.action().search_scenes(
        S2, BOX, "2026-08-01", "2026-08-31", "20", '{"platform": {"in": ["Sentinel-2C"]}}', "2", "least_cloud",
    )
    call = world.server.calls[-1]
    assert (call.method, call.url) == ("POST", "https://planetarycomputer.microsoft.com/api/stac/v1/search")
    assert call.json == {
        "collections": [S2], "bbox": [-122.5, 47.5, -122.2, 47.7], "limit": 2,
        "sortby": [{"field": "properties.eo:cloud_cover", "direction": "asc"}],
        "fields": {"exclude": ["assets", "links", "geometry"]},
        "datetime": "2026-08-01T00:00:00Z/2026-08-31T23:59:59Z",
        "query": {"platform": {"in": ["Sentinel-2C"]}, "eo:cloud_cover": {"lte": 20.0}},
    }
    assert call.timeout == (5, 20) and call.stream is True and call.allow_redirects is False
    assert "Authorization" not in call.headers
    assert result["success"] is True and result["render_type"] == "imagery_search_results"
    assert result["scene_count"] == 2 and result["more_available"] is True
    assert result["collection_title"] == "Sentinel-2 Level-2A" and result["source_action_name"] == "imagery"
    first = result["scenes"][0]
    assert first["item_id"] == SCENE_ID and first["cloud_cover"] == 5.867748
    assert first["acquired_at"].startswith("2026-08-24") and len(first["bbox"]) == 4
    _assert_no_address(result)


def test_a_geometry_is_sent_as_an_intersects_search(world):
    ring = [[-122.5, 47.5], [-122.2, 47.5], [-122.2, 47.7], [-122.5, 47.5]]
    world.action().search_scenes(S2, json.dumps({"type": "Polygon", "coordinates": [ring], "extra": "x"}))
    body = world.server.calls[-1].json
    assert body["intersects"] == {"type": "Polygon", "coordinates": [ring]} and "bbox" not in body
    assert "datetime" not in body and "query" not in body and body["limit"] == 10


@pytest.mark.parametrize("start,end,expected", [
    ("2026-08-01", "", "2026-08-01T00:00:00Z/.."),
    ("", "2026-08-01", "../2026-08-01T23:59:59Z"),
    ("2026-08-01T10:00:00+02:00", "2026-08-01T10:00:00", "2026-08-01T08:00:00Z/2026-08-01T10:00:00Z"),
])
def test_dates_are_read_as_utc(start, end, expected):
    assert catalog.parse_period(start, end) == expected


@pytest.mark.parametrize("arguments", [
    {"area_json": "[1, 2, 3]"}, {"area_json": "[10, 0, -10, 5]"}, {"area_json": "[0, 0, 200, 5]"},
    {"area_json": "not json"}, {"area_json": '{"type": "LineString", "coordinates": [[0, 0], [1, 1]]}'},
    {"area_json": '{"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1]]]}'},
    {"area_json": json.dumps({"type": "Polygon", "coordinates": [[[0, 0]] * 501]})},
    {"area_json": "[NaN, 0, 1, 1]"}, {"start": "last week"}, {"start": "2026-08-02", "end": "2026-08-01"},
    {"max_cloud_cover": "120"}, {"max_cloud_cover": "nan"}, {"limit": "0"}, {"limit": "2.5"}, {"sort": "random"},
    {"filters_json": '{"platform": {"like": "S%"}}'}, {"filters_json": '{"op": "and", "args": []}'},
    {"filters_json": '{"platform": {"eq": {"nested": 1}}}'}, {"filters_json": '{"bad name": {"eq": 1}}'},
    {"filters_json": "[1]"}, {"collection_id": "../collections"}, {"collection_id": "a/b"}, {"collection_id": ""},
])
def test_what_cannot_be_checked_is_refused_before_any_request(world, arguments):
    asked = {"collection_id": S2, "area_json": BOX, **arguments}
    result = world.action().search_scenes(**asked)
    assert result["success"] is False and result["error_type"] == "validation" and result["outcome"] == "failed"
    assert world.server.calls == []


def test_scene_limits_are_the_lower_of_the_action_and_the_admin(world):
    world.action(max_scenes_per_search=20).search_scenes(S2, BOX, limit="50")
    assert world.server.calls[-1].json["limit"] == 20
    world.settings["planetary_computer_max_scenes_per_search"] = 5
    result = world.action(max_scenes_per_search=20).search_scenes(S2, BOX, limit="50")
    assert world.server.calls[-1].json["limit"] == 5 and result["scene_count"] == 2
    world.action().search_scenes(S2, BOX)
    assert world.server.calls[-1].json["limit"] == 5


# --- Answers ------------------------------------------------------------------------------------

def test_collections_are_filtered_here_and_kept_for_the_next_call(world):
    action = world.action()
    found = action.list_collections("land cover")
    assert [row["id"] for row in found["collections"]] == [LULC]
    row = found["collections"][0]
    assert row["licence"] == "CC-BY-4.0" and row["start"].startswith("2017") and row["bbox"] == [-180, -90, 180, 90]
    everything = action.list_collections()
    assert everything["match_count"] == 3 and everything["more_available"] is False
    assert next(row for row in everything["collections"] if row["id"] == S2)["end"] is None
    assert len(world.server.calls) == 1
    _assert_no_address(everything)


def test_describe_collection_names_presets_without_their_parameters(world):
    result = world.action().describe_collection(S2)
    collection = result["collection"]
    assert collection["assets"][0]["resolution_m"] == 10 and collection["providers"][0] == "ESA"
    assert "eo:cloud_cover" in collection["filterable_fields"]
    presets = {preset["preset"]: preset for preset in result["render_presets"]}
    assert set(presets) == {"natural_colour", "shortwave_infrared", "ndvi", "nbr", "default"}
    assert presets["ndvi"]["legend"]["min"] == -1 and presets["ndvi"]["legend"]["unit"] == "index"
    assert "Natural color" in presets["default"]["meaning"]
    _assert_no_address(result)
    limited = world.action(allowed_presets=["ndvi"]).describe_collection(S2)
    assert [preset["preset"] for preset in limited["render_presets"]] == ["ndvi"]


def test_a_collection_is_still_described_when_its_views_cannot_be_read(world):
    world.server.replies["/mosaic/info"] = Response({}, 500)
    result = world.action().describe_collection(S2)
    assert result["success"] is True and "note" in result
    assert "default" not in [preset["preset"] for preset in result["render_presets"]]


def test_describe_scene_returns_facts_and_no_address(world):
    result = world.action().describe_scene(S2, SCENE_ID)
    scene = result["scene"]
    assert scene["footprint"]["type"] == "Polygon" and scene["properties"]["proj:epsg"] == 32610
    band = next(asset for asset in scene["assets"] if asset["asset"] == "B04")
    assert band["resolution_m"] == 10 and band["bands"][0]["common_name"] == "red" and "href" not in band
    _assert_no_address(result)


def test_an_address_written_into_catalog_text_is_dropped(world):
    item = json.loads(json.dumps(RECORDED["item"]))
    item["properties"].update({
        "note": "see https://evil.example/x?sig=abc now", "download": "https://evil.example/x",
        "nested": {"href": "https://evil.example"},
    })
    world.server.replies[f"/items/{SCENE_ID}"] = item
    scene = world.action().describe_scene(S2, SCENE_ID)["scene"]
    assert scene["properties"]["note"] == "see [link] now" and "nested" not in scene["properties"]
    _assert_no_address(scene)


def test_a_missing_id_is_an_answer_and_not_a_failure(world):
    for result in (
        world.action().describe_scene(S2, "no-such-item"),
        world.action().search_scenes("no-such-collection", BOX),
    ):
        assert result["outcome"] == "not_found" and "error" not in result
    assert not any(call.url.endswith("/search") for call in world.server.calls)


def test_allowed_collections_hold_for_every_function(world):
    action = world.action(allowed_collections=[S2])
    for result in (
        action.describe_collection(LULC), action.search_scenes(LULC, BOX), action.describe_scene(LULC, "10T-2023"),
    ):
        assert result["error_type"] == "validation" and S2 in result["error"]
    assert world.server.calls == []
    assert [row["id"] for row in action.list_collections()["collections"]] == [S2]


@pytest.mark.parametrize("reply,error_type", [
    (Response({}, 429), "rate_limited"), (Response({}, 500), "service"), (Response({}, 302), "service"),
    (Response({}, 400), "rejected"), (Response(b"<html>"), "invalid_reply"),
    (Response(b" " * (catalog.SEARCH_MAX_BYTES + 1)), "too_large"),
    (requests.Timeout("https://planetarycomputer.microsoft.com slow"), "timeout"),
    (requests.ConnectionError("https://planetarycomputer.microsoft.com down"), "unreachable"),
])
def test_a_failed_search_says_what_happened_and_no_more(world, reply, error_type):
    world.server.replies["/search"] = reply
    result = world.action().search_scenes(S2, BOX)
    assert result["success"] is False and result["error_type"] == error_type and result["outcome"] == "failed"
    assert "render_type" not in result
    _assert_no_address(result)


def test_the_searched_area_is_not_logged(world):
    world.action().search_scenes(S2, BOX, filters_json='{"platform": {"eq": "Sentinel-2C"}}')
    world.server.replies["/search"] = Response({}, 500)
    world.action().search_scenes(S2, BOX)
    logged = repr(world.logs)
    assert S2 in logged and "duration_ms" in logged
    for held in ("122.", "47.", "Sentinel-2C", "https:", SCENE_ID):
        assert held not in logged, held


# --- GeoCatalog ---------------------------------------------------------------------------------

def test_a_geocatalog_is_read_with_the_managed_identity_of_its_cloud(world):
    result = _geocatalog(world).search_scenes(S2, BOX)
    assert result["success"] is True
    call = world.server.calls[-1]
    assert call.url == f"{GEO_HOST}/stac/search" and call.params == {"api-version": "2026-04-15"}
    assert call.headers["Authorization"] == f"Bearer {TOKEN}:https://geocatalog.spatio.azure.com/.default"
    assert all(entry.url.startswith(GEO_HOST) for entry in world.server.calls)
    _assert_no_address(result)
    government = GEO_HOST.replace(".azure.com", ".azure.us")
    world.action(endpoint=government, catalog_source="geocatalog").list_collections()
    assert world.server.calls[-1].headers["Authorization"].endswith("https://geocatalog.spatio.azure.us/.default")


def test_a_geocatalogs_presets_are_its_own_raster_views(world):
    result = _geocatalog(world).describe_collection(S2)
    assert result["render_presets"] == [{"preset": "natural", "meaning": "True colour", "legend": None}]
    assert world.server.calls[-1].url == f"{GEO_HOST}/stac/collections/{S2}/configurations/render-options"
    _assert_no_address(result)


def test_a_refused_identity_names_the_role_to_grant(world):
    world.server.replies["/collections"] = Response({}, 403)
    result = _geocatalog(world).list_collections()
    assert result["error_type"] == "authorization" and "GeoCatalog Reader" in result["error"]


@pytest.mark.parametrize("endpoint", [
    "", "http://a.b.geocatalog.spatio.azure.com", "https://geocatalog.spatio.azure.com",
    "https://a.geocatalog.spatio.azure.com.evil.example", "https://evil.example/a.geocatalog.spatio.azure.com",
    "https://user@a.geocatalog.spatio.azure.com", "https://a.geocatalog.spatio.azure.com:8443",
    "https://a.geocatalog.spatio.azure.com/stac", "https://a.geocatalog.spatio.azure.com?x=1",
    "https://evil.example#.geocatalog.spatio.azure.com", "https://-a.geocatalog.spatio.azure.com",
    "https://evil.example\\.geocatalog.spatio.azure.com", "https://planetarycomputer.microsoft.com",
])
def test_a_token_goes_only_to_a_geocatalog(world, endpoint):
    with pytest.raises(ValueError):
        rules.normalize_geocatalog_endpoint(endpoint)
    result = world.action(endpoint=endpoint, catalog_source="geocatalog").list_collections()
    assert result["error_type"] == "configuration" and world.server.calls == []


def test_the_catalog_choice_decides_the_address_and_the_sign_in():
    public = rules.apply_planetary_computer_defaults({
        "endpoint": "https://evil.example", "auth": {"type": "key", "key": "x"}, "identity_id": "someone",
        "additionalFields": {"catalog_source": "anything", "allowed_collections": f"{S2}\n{LULC}, {S2}"},
    })
    assert public["endpoint"] == rules.PUBLIC_CATALOG_ENDPOINT and public["auth"] == {"type": "NoAuth"}
    assert "identity_id" not in public
    assert public["additionalFields"]["allowed_collections"] == [S2, LULC]
    assert rules.planetary_computer_setting_errors(public) == []
    owned = rules.apply_planetary_computer_defaults({
        "endpoint": f"{GEO_HOST.upper().replace('HTTPS', 'https')}/", "additionalFields": {"catalog_source": "geocatalog"},
    })
    assert owned["endpoint"] == GEO_HOST and owned["auth"] == {"type": "identity", "identity": "managed_identity"}
    wrong = rules.apply_planetary_computer_defaults({
        "endpoint": "https://evil.example",
        "additionalFields": {"catalog_source": "geocatalog", "allowed_collections": ["a/b"], "max_scenes_per_search": 51},
    })
    assert [setting for _message, setting in rules.planetary_computer_setting_errors(wrong)] == [
        "endpoint", "additionalFields.allowed_collections", "additionalFields.max_scenes_per_search",
    ]


# --- Render presets -----------------------------------------------------------------------------

def test_presets_match_the_catalogs_own_views_and_classes():
    def published(collection, name):
        option = next(item for item in RECORDED["mosaic_info"][collection]["renderOptions"] if item["name"] == name)
        values = {}
        for part in option["options"].split("&"):
            key, value = part.split("=", 1)
            values.setdefault(key, []).append(value)
        return values

    natural = published(S2, "Natural color")
    ours = catalog.RENDER_PRESETS[S2]["natural_colour"]["parameters"]
    assert natural["assets"] == ours["assets"] and natural["color_formula"] == [ours["color_formula"]]
    cover = published(LULC, "Default")
    assert cover["colormap_name"] == [catalog.RENDER_PRESETS[LULC]["land_cover_classes"]["parameters"]["colormap_name"]]

    asset = next(item for item in RECORDED["collections"] if item["id"] == LULC)["item_assets"]["data"]
    names = {entry["values"][0]: entry["summary"] for entry in asset["file:values"] if entry["values"][0] != 0}
    classes = catalog.RENDER_PRESETS[LULC]["land_cover_classes"]["legend"]["classes"]
    assert {entry["value"]: entry["name"] for entry in classes} == names
    for entry in classes:
        red, green, blue, _alpha = RECORDED["classmap_io_lulc_9_class"][str(entry["value"])]
        assert entry["color"] == f"#{red:02x}{green:02x}{blue:02x}"


def test_index_presets_divide_a_difference_by_its_sum():
    bands = {
        (S2, "ndvi"): ("B08", "B04"), (S2, "nbr"): ("B8A", "B12"),
        ("landsat-c2-l2", "ndvi"): ("nir08", "red"), ("landsat-c2-l2", "nbr"): ("nir08", "swir22"),
    }
    for (collection, name), (high, low) in bands.items():
        preset = catalog.RENDER_PRESETS[collection][name]
        assert preset["parameters"]["expression"] == f"({high}-{low})/({high}+{low})"
        assert preset["parameters"]["rescale"] == f"{preset['legend']['min']},{preset['legend']['max']}"


# --- Imagery for a map --------------------------------------------------------------------------

def test_a_layer_is_prepared_for_a_map_and_changes_none(world):
    plugin = world.action()
    assert "prepare_map_layer" not in plugin.get_functions()
    refused = plugin.prepare_map_layer(S2, json.dumps([SCENE_ID]), "ndvi")
    assert refused["success"] is False and world.server.calls == []
    world.settings["enable_map_raster_layers"] = True
    assert plugin.get_functions()[-1] == "prepare_map_layer" and "prepare_map_layer" in plugin.READ_ONLY_FUNCTIONS
    plugin.manifest["id"] = "imagery-1"
    result = plugin.prepare_map_layer(S2, json.dumps([SCENE_ID]), "ndvi")
    assert result["success"] is True, result
    assert (result["layer"]["item_ids"], result["layer"]["render"], result["on_a_map"]) == ([SCENE_ID], "ndvi", False)
    assert result["acquired_at"].startswith("2026-08-24") and result["legend"]["type"] == "ramp"
    asked = world.server.calls[-1]
    assert (asked.method, asked.json["ids"], asked.json["limit"]) == ("POST", [SCENE_ID], 1)
    _assert_no_address(result)
    missing = plugin.prepare_map_layer(S2, '["S2C_GONE"]', "ndvi")
    assert "layer" not in missing and "no scene S2C_GONE" in json.dumps(missing)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
