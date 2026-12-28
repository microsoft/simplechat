#!/usr/bin/env python3
# test_map_layer_functions.py
"""
Functional test for the agent functions that put imagery on a map.
Version: 1.0.460
Implemented in: 1.0.460

This test ensures that an imagery action prepares a layer without changing a map, that a map action builds
the layer again from the catalog for a person who may use that imagery action, that each change to a shared
map is one version and one change card, and that a map in a saved message gets working tiles for whoever may
read it, and never from text that somebody typed.
"""

import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "application" / "single_app"
sys.path.insert(0, str(ROOT / "functional_tests"))
sys.path.insert(0, str(APP_DIR))

from test_support import map_server_harness as harness  # noqa: E402
from test_support.map_data_files import parcels_store  # noqa: E402
from test_support.shared_map_harness import (  # noqa: E402
    STATE, ClientSession, map_action, reset_state, shared_map_modules,
)

CASES = json.loads((ROOT / "functional_tests" / "test_support" / "map_layer_contract_cases.json").read_text(encoding="utf-8"))
S2 = "sentinel-2-l2a"
SCENES = {
    "S2C_ONE": {"bbox": [-123.0, 46.8, -121.5, 47.8], "acquired_at": "2026-08-24T18:59:11.024Z"},
    "S2C_TWO": {"bbox": [-122.0, 47.0, -120.5, 48.0], "acquired_at": "2026-08-27T19:09:11Z"},
    "UNDATED": {"bbox": [-122.0, 47.0, -120.5, 48.0]},
    "CROSSES": {"bbox": [179.0, 47.0, -179.0, 48.0], "acquired_at": "2026-08-27T19:09:11Z"},
    "NO_BOX": {"bbox": None, "acquired_at": "2026-08-27T19:09:11Z"},
}
ACTION = {"id": "imagery-1", "name": "imagery", "type": "planetary_computer", "scope": "global", "is_global": True,
          "additionalFields": {"catalog_source": "public_catalog"}}
MAPS = {"name": "maps", "type": "azure_maps_openlayers", "auth": {"type": "key", "key": "synthetic-maps-key"}}


class Catalog:
    """Answers for the catalog's client, and counts what it was asked."""

    source = "public_catalog"

    def __init__(self):
        self.asked = []

    def published_views(self, _collection):
        return []

    def collection(self, collection):
        self.asked.append("collection")
        return {"id": collection, "title": "Sentinel-2 Level-2A", "resolutions_m": [10, 20, 60], "providers": ["ESA", "Microsoft"], "assets": []}

    def scenes_by_id(self, _collection, items):
        self.asked.append(("scenes", tuple(items)))
        return [{"item_id": item, **SCENES[item]} for item in items]


@pytest.fixture
def world(monkeypatch):
    reset_state()
    fresh = (
        "functions_map_layer_builder", "functions_map_layer_tokens", "functions_planetary_computer", "functions_azure_maps",
        "functions_azure_maps_lookup_action", "functions_azure_maps_services", "functions_azure_maps_lookup_limits",
    )
    saved = {name: sys.modules.pop(name, None) for name in fresh}
    with harness.make_client() as test_client, shared_map_modules() as modules:
        STATE["settings"].update({"enable_map_raster_layers": True, "enable_planetary_computer_action": True})
        builder = importlib.import_module("functions_map_layer_builder")
        catalog = Catalog()
        actions = {"imagery-1": ACTION}

        def resolve(user_id, action_ref, *, settings=None, **_kwargs):
            action = next((item for item in actions.values() if builder._action_ref(*builder.action_identity(item)) == action_ref), None)
            if action is None or user_id in action.get("refused_to", ()):
                raise PermissionError("no")
            return action

        monkeypatch.setattr(builder, "resolve_action_manifest", resolve)
        session = ClientSession(test_client)
        action = map_action(modules, session)
        type(action)._catalog_client_factory = staticmethod(lambda _manifest: catalog)
        yield SimpleNamespace(modules=modules, builder=builder, catalog=catalog, actions=actions, action=action, session=session, monkeypatch=monkeypatch)
    for name, module in saved.items():
        sys.modules.pop(name, None)
        if module is not None:
            sys.modules[name] = module


def reference(world, items=("S2C_ONE",), render="natural_colour", **changes):
    layer, _preset = world.builder.build_layer(ACTION, S2, list(items), render, client=world.catalog)
    return {**world.builder.layer_reference(ACTION, layer), **changes}


# --- Building a layer ---------------------------------------------------------------------------

def test_a_layer_is_built_from_what_the_catalog_says(world):
    layer, preset = world.builder.build_layer(ACTION, S2, '["S2C_ONE"]', "ndvi", client=world.catalog)
    assert layer["source"] == {
        "type": "planetary_computer", "action_id": "imagery-1", "action_scope": "global",
        "collection": S2, "item": "S2C_ONE", "render": "ndvi",
    }
    assert (layer["acquired_at"], layer["bounds"]) == ("2026-08-24T18:59:11Z", [-123.0, 46.8, -121.5, 47.8])
    assert layer["title"] == "Sentinel-2 Level-2A, ndvi, 24 Aug 2026"
    assert layer["attribution"] == "Sentinel-2 Level-2A: ESA, Microsoft"
    assert (layer["min_zoom"], layer["max_zoom"]) == (6, 14)
    assert layer["legend"]["type"] == "ramp" and "NDVI" in preset["meaning"]


def test_a_mosaic_covers_its_scenes_and_reads_them_in_one_request(world):
    layer, _preset = world.builder.build_layer(ACTION, S2, ["S2C_TWO", "S2C_ONE"], "natural_colour", client=world.catalog)
    assert layer["source"]["items"] == ["S2C_TWO", "S2C_ONE"] and "item" not in layer["source"]
    assert (layer["acquired_from"], layer["acquired_to"]) == ("2026-08-24T18:59:11Z", "2026-08-27T19:09:11Z")
    assert layer["bounds"] == [-123.0, 46.8, -120.5, 48.0] and layer["title"].endswith("24 Aug 2026 to 27 Aug 2026")
    assert world.catalog.asked.count(("scenes", ("S2C_TWO", "S2C_ONE"))) == 1
    undated, _preset = world.builder.build_layer(ACTION, S2, ["S2C_ONE", "UNDATED"], "natural_colour", client=world.catalog)
    assert not [name for name in undated if name.startswith("acquired")]


@pytest.mark.parametrize("items,render,said", [
    ([], "ndvi", "1 to 10 scenes"),
    ([f"S{index}" for index in range(11)], "ndvi", "1 to 10 scenes"),
    (["S2C_ONE", "S2C_ONE"], "ndvi", "names a scene twice"),
    (["https://evil.example/x"], "ndvi", "item_ids"),
    ("not json]", "ndvi", "item_ids"),
    (["S2C_ONE"], "rainbow", "render must be one of natural_colour"),
    (["CROSSES"], "ndvi", "180"),
    (["NO_BOX"], "ndvi", "no bounds"),
])
def test_what_cannot_be_drawn_is_refused_plainly(world, items, render, said):
    with pytest.raises(ValueError, match=said):
        world.builder.build_layer(ACTION, S2, items, render, client=world.catalog)


def test_an_actions_own_limits_hold(world):
    limited = {**ACTION, "additionalFields": {"catalog_source": "public_catalog", "allowed_collections": ["naip"]}}
    with pytest.raises(ValueError, match="reads only these collections: naip"):
        world.builder.build_layer(limited, S2, ["S2C_ONE"], "ndvi", client=world.catalog)
    limited["additionalFields"] = {"catalog_source": "public_catalog", "allowed_presets": ["nbr"]}
    with pytest.raises(ValueError, match="render must be one of nbr"):
        world.builder.build_layer(limited, S2, ["S2C_ONE"], "ndvi", client=world.catalog)


def test_a_layer_names_the_owner_of_a_group_or_personal_action(world):
    manifest = importlib.import_module("functions_action_manifest")
    identity = world.builder.action_identity
    assert identity(manifest.bind_action_origin(dict(ACTION), "group", "group-7")) == ("group", "group-7", "imagery-1")
    assert identity({"id": "a", "scope": "user", "user_id": "ana"}) == ("personal", "ana", "a")
    assert identity({"id": "a", "is_group": True, "group_id": "g"}) == ("group", "g", "a")
    assert identity({"id": "a", "is_global": True, "user_id": "ana"}) == ("global", "global", "a")
    layer, _preset = world.builder.build_layer(
        {**ACTION, "scope": "group", "is_global": False, "group_id": "group-7"}, S2, ["S2C_ONE"], "ndvi", client=world.catalog,
    )
    assert (layer["source"]["action_scope"], layer["source"]["action_owner_id"]) == ("group", "group-7")


# --- Who may use a reference --------------------------------------------------------------------

def test_a_reference_works_only_for_someone_who_may_use_its_action(world):
    given = reference(world)
    settings = STATE["settings"]
    build = lambda who="ana", item=given, rules=settings: world.builder.layer_from_reference(  # noqa: E731
        who, item, rules, client_factory=lambda _manifest: world.catalog,
    )
    assert build()["source"]["item"] == "S2C_ONE"
    world.catalog.asked.clear()
    refused = [
        lambda: build(item={**given, "action_ref": "action:v1:global:Z2xvYmFs:bm9wZQ"}),
        lambda: build(item={**given, "source": {"type": "planetary_computer"}}),
        lambda: build(item={**given, "url": "https://evil.example/{z}/{x}/{y}"}),
        lambda: build(item={name: value for name, value in given.items() if name != "action_ref"}),
        lambda: build(rules={**settings, "enable_map_raster_layers": False}),
        lambda: build(rules={**settings, "enable_planetary_computer_action": False}),
    ]
    world.actions["imagery-1"] = {**ACTION, "refused_to": ("ben",)}
    refused.append(lambda: build(who="ben"))
    for call in refused:
        with pytest.raises(ValueError):
            call()
    for change in ({"type": "openapi"}, {"is_enabled": False}):
        world.actions["imagery-1"] = {**ACTION, **change}
        with pytest.raises(ValueError, match="isn't available to you"):
            build()
    assert world.catalog.asked == [], "Nothing is asked of a catalog before the person is known to be allowed."


# --- The shared map -----------------------------------------------------------------------------

def test_imagery_goes_on_the_shared_map_one_version_at_a_time(world):
    action = world.action
    map_id = action.open_map(title="Fire season")["map_id"]
    added = action.add_map_layer(json.dumps(reference(world)))
    assert added["success"] is True, added
    assert (added["render_type"], added["layer_changes"], added["layer"]["id"]) == ("shared_map_change", {"added": 1}, "L-0001")
    assert added["shared_map"]["action"] == "add_layer" and "Added the imagery layer" in added["summary"]

    again = action.add_map_layer(json.dumps(reference(world)))
    assert "layer_changes" not in again and again["shared_map"]["version"] == added["shared_map"]["version"]
    assert "No change" in again["summary"]

    second = action.add_map_layer(json.dumps(reference(world, render="ndvi", title="Vegetation")))
    changed = action.update_map_layer("L-0002", '{"opacity": 0.4, "visible": false}')
    assert changed["layer_changes"] == {"updated": 1} and changed["layer"]["opacity"] == 0.4
    assert changed["shared_map"]["version"] == second["shared_map"]["version"] + 1

    summary = action.get_map_summary()
    assert [(item["id"], item["title"], item["visible"]) for item in summary["layers"]] == [
        ("L-0001", "Sentinel-2 Level-2A, natural colour, 24 Aug 2026", True), ("L-0002", "Vegetation", False),
    ]
    assert "source" not in summary["layers"][0]

    removed = action.remove_map_layer("L-0001", "Cloudy")
    assert removed["layer_changes"] == {"removed": 1} and "Removed" in removed["summary"]
    client, actor = action._shared_map_client(), action._shared_map_actor()
    assert [item["id"] for item in client.snapshot(actor, map_id)["layers"]] == ["L-0002"]
    earlier = client.snapshot(actor, map_id, as_of_version=second["shared_map"]["version"])
    assert [item["id"] for item in earlier["layers"]] == ["L-0001", "L-0002"]


def test_the_background_is_one_the_map_server_offers(world):
    action = world.action
    action.open_map(title="Fire season")
    set_to = action.set_basemap("microsoft.imagery")
    assert (set_to["success"], set_to["basemap"]) == (True, "microsoft.imagery"), set_to
    same = action.set_basemap("microsoft.imagery")
    assert "basemap" not in same and "Kept" in same["summary"]
    refused = action.set_basemap("microsoft.weather.radar.main")
    assert refused["success"] is False


def test_a_layer_that_cannot_be_added_leaves_the_map_alone(world):
    action = world.action
    version = action.open_map(title="Fire season")["shared_map"]["version"]
    for call in (
        lambda: action.add_map_layer("{}"),
        lambda: action.add_map_layer(json.dumps(reference(world, title="x" * 200))),
        lambda: action.update_map_layer("L-0001", '{"source": {}}'),
        lambda: action.update_map_layer("../changes", '{"opacity": 1}'),
        lambda: action.remove_map_layer("L-0009", "x"),
    ):
        result = call()
        assert result["success"] is False and result["error"], result
    summary = action.get_map_summary()
    assert summary["version"] == version


def test_layer_functions_follow_the_switch_the_role_and_the_servers_version(world):
    module = world.modules.functions_shared_map_action
    names = {"add_map_layer", "update_map_layer", "remove_map_layer"}
    assert names <= set(module.shared_map_functions())
    world.action.open_map(title="Fire season")
    given = json.dumps(reference(world))

    client_class = world.modules.functions_shared_maps.MapServerClient
    current = client_class.server_version
    client_class.server_version = lambda _self: (0, 3, 0)
    refused = world.action.add_map_layer(given)
    summary = world.action.get_map_summary()
    assert refused["error_type"] == "map_server_outdated" and summary["layers"] == []
    client_class.server_version = current

    # A map server that keeps catalog layers and doesn't know uploaded files yet.
    uploaded = next(case["layer"] for case in CASES["accepted"] if case["layer"]["source"]["type"] == "uploaded_raster")
    world.monkeypatch.setattr(world.builder, "raster_layer", lambda *_args: uploaded)
    client_class.server_version = lambda _self: (0, 9, 0)
    refused = world.action.add_map_layer('{"document_id": "doc-1"}')
    assert refused["error_type"] == "map_server_outdated" and "GeoTIFF" in refused["error"]
    client_class.server_version = current
    added = world.action.add_map_layer('{"document_id": "doc-1"}')
    assert added["success"] is True and added["layer"]["title"] == uploaded["title"], added

    STATE["settings"]["enable_map_raster_layers"] = False
    assert not names & set(module.shared_map_functions()) and "set_basemap" in module.shared_map_functions()
    refused = world.action.add_map_layer(given)
    assert refused["error_type"] == "layers_off"
    STATE["settings"]["enable_map_raster_layers"] = True

    source = (APP_DIR / "functions_shared_map_action.py").read_text(encoding="utf-8")
    assert source.count("self._writable_map(client, actor, map_id)") == 6, "Every change checks who may write."


# --- A map in a reply ---------------------------------------------------------------------------

@pytest.fixture
def inline(world, monkeypatch):
    kernel = SimpleNamespace(KernelPlugin=type("KernelPlugin", (), {}))
    monkeypatch.setitem(sys.modules, "semantic_kernel.functions.kernel_plugin", kernel)
    base = SimpleNamespace(BasePlugin=type("BasePlugin", (), {"__init__": lambda self, manifest=None: None}))
    monkeypatch.setitem(sys.modules, "semantic_kernel_plugins.base_plugin", base)
    # A map in a reply uses the real module, where the shared map harness has a stand-in.
    stand_in = sys.modules.pop("functions_azure_maps", None)
    path = APP_DIR / "semantic_kernel_plugins" / "azure_maps_openlayers_plugin.py"
    spec = importlib.util.spec_from_file_location("azure_maps_plugin_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    build = module.layers_from_references
    monkeypatch.setattr(module, "layers_from_references", lambda *args, **kwargs: build(
        *args, **kwargs, client_factory=lambda _manifest: world.catalog,
    ))
    yield SimpleNamespace(
        plugin=module.AzureMapsOpenLayersPlugin(MAPS), tokens=importlib.import_module("functions_map_layer_tokens"),
        maps=importlib.import_module("functions_azure_maps"),
    )
    sys.modules.pop("functions_azure_maps", None)
    if stand_in is not None:
        sys.modules["functions_azure_maps"] = stand_in


def test_a_map_in_a_reply_carries_layers_with_tokens_for_the_person_asking(world, inline):
    layers = [reference(world), reference(world, items=("S2C_TWO",), render="ndvi")]
    result = inline.plugin.create_map_visualization("Fire", layers_json=json.dumps(layers))
    assert result["success"] is True, result
    payload = result["map_payload"]
    assert [(item["id"], item["order"]) for item in payload["layers"]] == [("L-0001", 1), ("L-0002", 2)]
    assert "2 imagery layers" in result["summary"]
    assert -123.0 < payload["view"]["center"][0] < -120.5, "A map with imagery only opens on the imagery."
    user = STATE["identity"][0]
    allowed = inline.tokens.read_layer_tile_token(payload["layers"][0]["tile_token"], user)
    assert allowed["source"]["item"] == "S2C_ONE"
    plain = inline.plugin.create_map_visualization("Points", locations_json='[{"longitude": 1, "latitude": 2}]')
    assert "layers" not in plain["map_payload"]
    refused = inline.plugin.create_map_visualization("Fire", layers_json=json.dumps([{"url": "https://evil.example"}]))
    assert refused["success"] is False and refused["error_type"] == "validation"
    too_many = inline.plugin.create_map_visualization("Fire", layers_json=json.dumps(layers * 5))
    assert too_many["success"] is False


def test_a_map_in_a_reply_draws_an_uploaded_file_above_its_imagery(world, inline):
    STATE["settings"].update({"enable_map_data_layers": True, "enable_enhanced_citations": True})
    STATE["map_files"]["doc-1"] = (parcels_store(), "parcels.geojson", "group")
    result = inline.plugin.create_map_visualization(
        "Fire", layers_json=json.dumps([reference(world)]),
        data_layers_json=json.dumps([{"document_id": "doc-1", "layer": "parcels", "style": {"color_by": "priority"}}]),
    )
    assert result["success"] is True, result
    imagery, data = result["map_payload"]["layers"]
    assert (imagery["kind"], data["kind"], data["order"], data["feature_count"]) == ("raster", "vector", 2, 4)
    assert "1 imagery layer, 1 data layer" in result["summary"]
    assert "coordinates" not in json.dumps(data), "The features stay in the file."
    allowed = inline.tokens.read_layer_tile_token(data["tile_token"], STATE["identity"][0])
    assert allowed["source"]["document_id"] == "doc-1" and allowed["properties"] == ["priority"]
    renewed = inline.tokens.renew_layer_tile_token(data["tile_token"], "colleague")
    assert inline.tokens.read_layer_tile_token(renewed, "colleague")["properties"] == ["priority"]
    alone = inline.plugin.create_map_visualization("Parcels", data_layers_json=json.dumps([{"document_id": "doc-1", "layer": "parcels"}]))
    assert alone["success"] is True and -122.1 < alone["map_payload"]["view"]["center"][0] < -121.8
    for wrong in ([{"layer": "parcels"}], [{"document_id": "doc-1", "file_id": "file-1"}], [{"file_id": "file-1"}], [{"document_id": "doc-1", "url": "https://evil.example"}], [{"document_id": "doc-2"}], ["doc-1"]):
        assert inline.plugin.create_map_visualization("Parcels", data_layers_json=json.dumps(wrong))["success"] is False


def test_a_map_in_a_reply_draws_a_file_the_agent_saved(world, inline):
    STATE["settings"].update({"enable_map_data_layers": True, "enable_enhanced_citations": True})
    user, conversation = STATE["identity"][:2]
    cells = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-122, 47]}, "properties": {"risk": 3}},
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-121, 48]}, "properties": {"risk": 9}},
    ]}
    STATE["blobs"]["cells"] = json.dumps(cells).encode("utf-8")
    STATE["file_readers"][conversation] = {user}
    STATE["saved_files"]["file-1"] = {
        "id": "file-1", "conversation_id": conversation, "role": "file", "filename": "Risk.geojson",
        "file_content_source": "blob", "blob_container": "chat", "blob_path": "cells",
        "metadata": {
            "is_generated_chat_artifact": True, "generated_artifact_capability": "action_file",
            "generated_artifact_output_format": "geojson",
        },
    }
    result = inline.plugin.create_map_visualization(
        "Risk", data_layers_json=json.dumps([{"file_id": "file-1", "style": {"color_by": "risk"}}]),
    )
    assert result["success"] is True, result
    layer = result["map_payload"]["layers"][0]
    assert (layer["title"], layer["feature_count"]) == ("Risk", 2)
    allowed = inline.tokens.read_layer_tile_token(layer["tile_token"], user)
    assert allowed["source"] == {
        "type": "generated_vector", "conversation_id": conversation, "file_id": "file-1", "layer_key": "l0",
    }
    assert allowed["properties"] == ["risk"]


def test_a_saved_map_gets_new_tokens_for_whoever_reads_it(world, inline):
    result = inline.plugin.create_map_visualization("Fire", layers_json=json.dumps([reference(world)]))
    message = {"role": "assistant", "content": "", "agent_citations": [{"function_result": json.dumps(result)}]}
    shown = inline.maps.refresh_azure_maps_message_citations([message], "colleague")[0]
    layer = json.loads(shown["agent_citations"][0]["function_result"])["map_payload"]["layers"][0]
    assert inline.tokens.read_layer_tile_token(layer["tile_token"], "colleague")["source"]["item"] == "S2C_ONE"
    with pytest.raises(inline.tokens.LayerTileError):
        inline.tokens.read_layer_tile_token(layer["tile_token"], STATE["identity"][0])
    old = inline.tokens.create_layer_tile_token(result["map_payload"]["layers"][0], "ana", now=1000)
    renewed = inline.tokens.renew_layer_tile_token(old, "ben")
    assert inline.tokens.read_layer_tile_token(renewed, "ben")["max_zoom"] == 14
    assert inline.tokens.renew_layer_tile_token(old, "") is None


def test_a_map_somebody_typed_or_changed_gets_no_imagery(world, inline):
    result = inline.plugin.create_map_visualization("Fire", layers_json=json.dumps([reference(world)]))
    payload = result["map_payload"]
    token = payload["layers"][0]["tile_token"]
    # In the text of a message a layer keeps the token it came with, which works for nobody else.
    content = f"{inline.maps.AZURE_MAPS_INLINE_BLOCK_PREFIX}{json.dumps(payload)}}}"
    assert token in inline.maps.refresh_azure_maps_message_content(content)
    # A layer with no token of ours, whatever it says, gets none.
    forged = {**payload, "layers": [{**payload["layers"][0], "tile_token": "made-up"}, {"source": {"item": "x"}}, "x"]}
    shown = inline.maps.refresh_azure_maps_map_payload(forged, "ben")
    assert [layer["tile_token"] for layer in shown["layers"]] == [None, None]
    routes = "".join(
        (APP_DIR / name).read_text(encoding="utf-8")
        for name in ("route_backend_conversations.py", "route_backend_collaboration.py", "route_frontend_conversations.py")
    )
    assert "refresh_azure_maps_message_citations(all_items, user_id)" in routes
    assert "refresh_azure_maps_message_citations(messages, current_user['user_id'])" in routes


def test_the_v2_interface_knows_the_functions_that_draw_no_map(world):
    names = world.modules.functions_shared_map_action.SHARED_MAP_FUNCTION_NAMES
    text = (ROOT / "application/v2_ui/src/lib/inlineMaps.ts").read_text(encoding="utf-8")
    assert not [name for name in names if f"'{name}'" not in text]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
