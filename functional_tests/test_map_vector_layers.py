#!/usr/bin/env python3
# test_map_vector_layers.py
"""
Functional test for data layers: uploaded map files drawn on maps.
Version: 1.0.486
Implemented in: 1.0.465

This test ensures that a layer's colors come from what the file holds, that a map keeps a record of the file and
never its features, that only someone who can read a file can add it, that a new color is a new version with the
earlier one kept, and that features are served whole, or near a box, or not at all, only to the person a token
was made for and only while the file is there and not held. From 1.0.486 a layer can also be a file an action
saved in a conversation: only someone in that conversation can draw it, and whoever opens the map sees it.
"""

import ast
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "application" / "single_app"
sys.path.insert(0, str(ROOT / "functional_tests"))
sys.path.insert(0, str(APP_DIR))

from content_screening.contracts import DocumentHeldError  # noqa: E402
from map_layer_styles import CATEGORY_COLORS, OTHER_COLOR, RAMPS, resolve_style  # noqa: E402
from test_support import map_server_harness as harness  # noqa: E402
from test_support.map_data_files import feature, parcels, parcels_store, square, store_of  # noqa: E402
from test_support.shared_map_harness import (  # noqa: E402
    DOCUMENTS, STATE, ClientSession, map_action, reset_state, shared_map_modules,
)

HEADERS = harness.actor_headers()
ON = {"enable_map_data_layers": True, "enable_enhanced_citations": True}


@pytest.fixture
def world():
    reset_state()
    with harness.make_client() as test_client, shared_map_modules() as modules:
        STATE["settings"].update(ON)
        STATE["map_files"]["doc-1"] = (parcels_store(), "parcels.geojson", "group")
        DOCUMENTS["group"].upsert_item({"id": "doc-1", "group_id": "team-1"})
        session = ClientSession(test_client)
        yield SimpleNamespace(
            action=map_action(modules, session), layers=modules.functions_map_data_layers,
            tokens=modules.functions_map_layer_tokens, modules=modules, client=test_client,
        )


# --- Colors -------------------------------------------------------------------------------------

def test_naming_a_property_is_enough_to_color_by_it():
    properties = parcels_store().properties
    by_text = resolve_style({"color_by": "priority"}, properties)["color_by"]
    assert by_text == {
        "type": "categories", "property": "priority", "other_color": OTHER_COLOR,
        "categories": [{"value": "High", "color": CATEGORY_COLORS[0]}, {"value": "Low", "color": CATEGORY_COLORS[1]}],
    }
    by_number = resolve_style('{"color_by": {"property": "acres", "ramp": "blue", "unit": "acres"}}', properties)["color_by"]
    assert (by_number["type"], by_number["min"], by_number["max"], by_number["unit"]) == ("range", 0, 7.5, "acres")
    assert [stop["color"] for stop in by_number["stops"]] == list(RAMPS["blue"])
    assert (by_number["stops"][0]["value"], by_number["stops"][-1]["value"]) == (0, 7.5)
    assert resolve_style(None, properties)["color_by"] is None


def test_chosen_values_and_colors_are_kept():
    properties = parcels_store().properties
    rule = {"property": "priority", "categories": [{"value": "High", "color": "#A32D2D"}], "other_color": "#cccccc"}
    chosen = resolve_style({"color": "#185FA5", "line_width": 3, "color_by": rule}, properties)
    assert (chosen["color"], chosen["line_width"]) == ("#185fa5", 3)
    assert chosen["color_by"]["categories"] == [{"value": "High", "color": "#a32d2d"}]
    # Numbers can be classes too, when asked for.
    assert resolve_style({"color_by": {"property": "acres", "type": "categories"}}, properties)["color_by"]["type"] == "categories"


@pytest.mark.parametrize("style, said", [
    ({"color_by": "owner"}, "no property named owner. It has: number, priority"),
    ({"color_by": {"property": "priority", "categories": ["high"]}}, 'set to "high". The values are: High, Low'),
    ({"color_by": {"property": "acres", "categories": [True]}}, "set to true"),
    ({"color_by": {"property": "priority", "type": "range"}}, "holds no numbers"),
    ({"color_by": {"property": "notes"}}, "too many different values"),
    ({"color_by": {"property": "acres", "ramp": "rainbow"}}, "ramp must be one of yellow_red"),
    ({"color_by": {"property": "acres", "min": 9, "max": 1}}, "min must be less than max"),
    ({"color_by": {"property": "priority", "url": "x"}}, "unknown part: url"),
    ({"color": "red"}, "must be a color"), ({"icon": "x"}, "unknown part: icon"), ("[1]", "JSON object"), ("{", "JSON object"),
])
def test_a_style_that_cannot_be_drawn_says_why(style, said):
    with pytest.raises(ValueError, match=said.replace("[", "\\[")):
        resolve_style(style, parcels_store().properties)


def test_more_values_than_colors_asks_which_matter():
    many = store_of([feature(square(index, 0), kind=f"K{index:02d}") for index in range(20)]).properties
    with pytest.raises(ValueError, match="20 different values and a layer shows up to 12.*K00"):
        resolve_style({"color_by": "kind"}, many)
    assert len(resolve_style({"color_by": {"property": "kind", "categories": ["K19", "K03"]}}, many)["color_by"]["categories"]) == 2


# --- Adding a layer -----------------------------------------------------------------------------

def test_a_file_goes_on_the_shared_map_as_a_record_and_not_as_features(world):
    action = world.action
    map_id = action.open_map(title="Survey")["map_id"]
    added = action.add_document_features_to_map("doc-1", layer="parcels", style_json='{"color_by": "priority"}', label_property="number")
    assert added["success"] is True, added
    assert added["layer"] == {
        "id": "L-0001", "kind": "vector", "title": "parcels", "opacity": 1, "visible": True, "order": 1,
        "feature_count": 4, "label_property": "number", "colored_by": "priority",
    }
    assert 'Added the data layer "parcels"' in added["summary"] and added["layer_changes"] == {"added": 1}
    view = world.client.get(f"/v1/maps/{map_id}/snapshot", headers=HEADERS)
    stored = view.json()["layers"][0] if view.status_code == 200 else action._shared_map_client().snapshot(action._shared_map_actor(), map_id)["layers"][0]
    assert stored["source"] == {"type": "uploaded_vector", "document_id": "doc-1", "document_scope": "group", "layer_key": "l0"}
    assert stored["bounds"][0] == -122 and "coordinates" not in json.dumps(stored)

    # A different color is a change to the same layer, checked against the file, and the earlier version keeps its own.
    before = added["shared_map"]["version"]
    recolored = action.update_map_layer("L-0001", '{"style": {"color_by": "acres"}, "opacity": 0.5}')
    assert recolored["success"] is True and recolored["layer"]["colored_by"] == "acres", recolored
    client, actor = action._shared_map_client(), action._shared_map_actor()
    colored = lambda version: client.snapshot(actor, map_id, as_of_version=version)["layers"][0]["style"]["color_by"]["type"]  # noqa: E731
    assert (colored(before), colored(before + 1)) == ("categories", "range")
    refused = action.update_map_layer("L-0001", '{"style": {"color_by": "owner"}}')
    assert refused["success"] is False and "no property named owner" in refused["error"]
    assert "No change" in action.add_document_features_to_map("doc-1", layer="parcels")["summary"]


def test_a_layer_of_one_point_can_still_be_opened(world):
    world.action.open_map(title="Survey")
    well = world.action.add_document_features_to_map("doc-1", layer="wells", title="Wells")
    assert well["success"] is True and (well["layer"]["title"], well["layer"]["feature_count"]) == ("Wells", 1)


def test_only_what_the_person_can_read_is_added(world):
    action = world.action
    version = action.open_map(title="Survey")["shared_map"]["version"]
    STATE["map_files"]["held"] = DocumentHeldError()
    for arguments, said in (
        ({"document_id": "doc-2"}, "available to you"), ({"document_id": "held"}, ""), ({"document_id": "doc-1"}, "has 4 layers. Name one"),
        ({"document_id": "doc-1", "layer": "lots"}, "no layer named lots"), ({"document_id": "doc-1", "layer": "plans"}, "nothing to draw"),
        ({"document_id": "doc-1", "layer": "roads", "label_property": "owner"}, "no property named owner"),
    ):
        refused = action.add_document_features_to_map(**arguments)
        assert refused["success"] is False and said in refused["error"] and refused["error_type"] != "unexpected", refused
    assert action.get_map_summary()["version"] == version
    # Someone who can't read the file can't recolor it either, but can still turn it down.
    action.add_document_features_to_map("doc-1", layer="roads")
    del STATE["map_files"]["doc-1"]
    assert action.update_map_layer("L-0001", '{"style": {"color": "#000000"}}')["success"] is False
    assert action.update_map_layer("L-0001", '{"opacity": 0.2}')["success"] is True


def test_the_functions_follow_the_switches(world):
    offered = world.modules.functions_shared_map_action.shared_map_functions
    data, both, imagery = "add_document_features_to_map", {"update_map_layer", "remove_map_layer"}, "add_map_layer"
    assert {data, *both} <= set(offered()) and imagery not in offered()
    STATE["settings"]["enable_enhanced_citations"] = False
    assert not {data, *both} & set(offered())
    STATE["settings"].update({"enable_enhanced_citations": True, "enable_map_data_layers": False, "enable_map_raster_layers": True})
    assert {imagery, *both} <= set(offered()) and data not in offered()
    assert world.action.add_document_features_to_map("doc-1", layer="roads")["error_type"] == "layers_off"
    assert "Data layers" in world.action.add_document_features_to_map("doc-1", layer="roads")["error"]


def test_an_older_map_server_is_not_sent_a_data_layer(world, monkeypatch):
    world.action.open_map(title="Survey")
    monkeypatch.setattr(world.modules.functions_shared_maps.MapServerClient, "server_version", lambda _self: (0, 8, 0))
    assert world.action.add_document_features_to_map("doc-1", layer="roads")["error_type"] == "map_server_outdated"


# --- The map server -----------------------------------------------------------------------------

def record(number, **fields):
    return {
        "kind": "vector", "title": f"Layer {number}", "bounds": [-122, 47, -121, 48], "feature_count": 3, "vertex_count": 9,
        "source": {"type": "uploaded_vector", "document_id": f"doc-{number}", "document_scope": "personal", "layer_key": "l0"},
        "style": {"color": "#185fa5"}, **fields,
    }


def imagery():
    cases = json.loads((ROOT / "functional_tests" / "test_support" / "map_layer_contract_cases.json").read_text(encoding="utf-8"))
    return cases["accepted"][0]["layer"]


def test_data_and_imagery_are_counted_apart_and_undone_alike():
    with harness.make_client(harness.make_settings(max_layers=1, max_vector_layers=2)) as client:
        map_id = harness.create_map(client, HEADERS)

        def add(layer):
            return client.post(f"/v1/maps/{map_id}/layers", json={"layer": layer}, headers=HEADERS)

        assert [add(layer).status_code for layer in (record(1), imagery(), record(2))] == [201, 201, 201]
        full = add(record(3))
        assert full.status_code == 409 and "up to 2 data layers" in full.json()["message"]
        view = client.get(f"/v1/maps/{map_id}/snapshot", headers=HEADERS).json()
        assert view["summary"] == "No features yet in 1 phase, with 1 imagery layer and 2 data layers."

        def change(layer_id, changes):
            return client.patch(f"/v1/maps/{map_id}/layers/{layer_id}", json={"changes": changes}, headers=HEADERS)

        assert change("L-0002", {"style": {"color": "#000000"}}).json()["error"] == "invalid_layer", "Imagery has no style."
        restyled = change("L-0001", {"style": {"color": "#000000"}, "label_property": "name"}).json()
        assert restyled["layer"]["style"]["fill_opacity"] == 0.25
        item = client.get(f"/v1/maps/{map_id}/changes", headers=HEADERS).json()["items"][-1]
        undone = client.post(f"/v1/maps/{map_id}/changes/C-{item['version']:06d}:undo", headers=harness.actor_headers(can_restore=True))
        assert undone.status_code == 200, undone.text
        layer = client.get(f"/v1/maps/{map_id}/snapshot", headers=HEADERS).json()["layers"][0]
        assert (layer["style"]["color"], layer["label_property"]) == ("#185fa5", None)


# --- Serving features ---------------------------------------------------------------------------

def token_for(world, *, layer="parcels", user="reader", **options):
    record_ = world.layers.build_document_layer("user-1", "doc-1", {**STATE["settings"]}, layer=layer, **options)
    return world.tokens.create_layer_tile_token(record_, user)


def ask(world, token, box=None, user="reader"):
    return world.layers.layer_features(token, user, STATE["settings"], world.layers.parse_box(box))


def refused(world, *args, **kwargs):
    with pytest.raises(world.tokens.LayerTileError) as error:
        ask(world, *args, **kwargs)
    return error.value.status, error.value.code


def test_a_small_layer_is_sent_whole_with_plain_properties(world):
    answer = ask(world, token_for(world))
    assert answer["complete"] is True and [item["id"] for item in answer["features"]] == [0, 1, 2, 3]
    first = answer["features"][0]
    assert first["geometry"] == parcels()[0]["geometry"], "Coordinates are never thinned."
    assert first["properties"]["priority"] == "High" and len(first["properties"]["notes"]) == 503
    json.dumps(answer, allow_nan=False)


def test_a_large_layer_is_sent_only_near_the_box(world, monkeypatch):
    token = token_for(world)
    monkeypatch.setattr(world.layers, "MAX_FEATURES", 2)
    assert ask(world, token) == {"type": "FeatureCollection", "complete": False, "features": [], "reason": "too_many"}
    near = ask(world, token, "-122.01,46.9,-121.93,47.1")
    assert [item["id"] for item in near["features"]] == [0, 1] and near["complete"] is False and "reason" not in near
    assert ask(world, token, "-123,46,-121,48")["reason"] == "too_many"
    assert ask(world, token, "10,10,11,11")["features"] == []
    monkeypatch.setattr(world.layers, "MAX_VERTICES", 4)
    assert ask(world, token, "-122.01,46.9,-121.98,47.1")["reason"] == "too_detailed"


def test_what_a_layer_is_colored_and_labeled_by_is_always_sent(world):
    wide = [feature(square(0, 0), **{f"p{index:02d}": index for index in range(60)}, last="A")]
    STATE["map_files"]["doc-1"] = (store_of(wide), "wide.geojson", "group")
    token = token_for(world, layer="", style={"color_by": "last"}, label_property="p59")
    sent = ask(world, token)["features"][0]
    assert list(sent["properties"])[:2] == ["last", "p59"] and len(sent["properties"]) == 40 and sent["properties_left_out"] == 21


def test_features_are_only_for_the_person_and_while_the_file_may_be_read(world):
    token = token_for(world)
    assert refused(world, token, user="someone") == (403, "token_invalid")
    assert refused(world, "nonsense") == (403, "token_invalid")
    expired = world.tokens.create_layer_tile_token(
        world.layers.build_document_layer("user-1", "doc-1", STATE["settings"], layer="roads"), "reader", now=1000,
    )
    assert refused(world, expired) == (401, "token_expired")
    tile = world.tokens.create_layer_tile_token(imagery(), "reader")
    assert refused(world, tile) == (400, "invalid_layer")
    for box in ("1,2,3", "a,b,c,d", "5,0,1,1", "nan,0,1,1", "0,0,1,1" * 100):
        assert refused(world, token, box) == (400, "invalid_box")

    STATE["settings"]["enable_map_data_layers"] = False
    assert refused(world, token) == (404, "layers_off")
    STATE["settings"]["enable_map_data_layers"] = True
    # Keeping new files and drawing ones that are kept are different things.
    STATE["settings"]["enable_enhanced_citations"] = False
    assert ask(world, token)["complete"] is True
    held = STATE["map_files"]["doc-1"]
    STATE["map_files"]["doc-1"] = DocumentHeldError()
    assert refused(world, token) == (404, "layer_unavailable")
    STATE["map_files"]["doc-1"] = held
    DOCUMENTS["group"].records.clear()
    assert refused(world, token) == (404, "layer_unavailable")


# --- A file saved in a conversation -------------------------------------------------------------

FILE_ID = "conv-personal_generated_file_1"


def save_file(file_id=FILE_ID, conversation="conv-personal", features=None, **message):
    """What create_geojson_file leaves behind: a file message, and the file in storage."""
    cells = features or [
        feature(square(-122 + index * 0.05, 47), cell=f"C{index}", risk=index * 10) for index in range(4)
    ]
    for cell in cells:
        cell.pop("layer", None)
    path = f"owner/{conversation}/generated/{file_id}/Risk by cell.geojson"
    metadata = {
        "is_generated_chat_artifact": True, "generated_artifact_capability": "action_file",
        "generated_artifact_output_format": "geojson", "generated_artifact_content_sha256": file_id,
        **message.pop("metadata", {}),
    }
    STATE["blobs"][path] = json.dumps({"type": "FeatureCollection", "features": cells}).encode("utf-8")
    STATE["saved_files"][file_id] = {
        "id": file_id, "conversation_id": conversation, "role": "file", "filename": "Risk by cell.geojson",
        "file_content_source": "blob", "blob_container": "chat", "blob_path": path, "metadata": metadata, **message,
    }
    STATE["file_readers"][conversation] = {STATE["identity"][0], "user-1"}
    return path


def test_computed_cells_become_a_colored_layer(world):
    save_file()
    map_id = world.action.open_map(title="Risk")["map_id"]
    added = world.action.add_document_features_to_map(
        file_id=FILE_ID, style_json='{"color_by": {"property": "risk", "ramp": "yellow_red"}}', label_property="cell",
    )
    assert added["success"] is True, added
    assert (added["layer"]["title"], added["layer"]["feature_count"], added["layer"]["colored_by"]) == ("Risk by cell", 4, "risk")
    client, actor = world.action._shared_map_client(), world.action._shared_map_actor()
    stored = client.snapshot(actor, map_id)["layers"][0]
    assert stored["source"] == {
        "type": "generated_vector", "conversation_id": "conv-personal", "file_id": FILE_ID, "layer_key": "l0",
    }
    assert "coordinates" not in json.dumps(stored)

    recolored = world.action.update_map_layer("L-0001", '{"style": {"color_by": "cell"}}')
    assert recolored["success"] is True and recolored["layer"]["colored_by"] == "cell", recolored
    again = world.action.add_document_features_to_map(file_id=FILE_ID)
    assert "No change" in again["summary"]

    # Someone else who opened the map gets the cells, though they are not in the conversation that made them.
    token = world.tokens.create_layer_tile_token(stored, "reader")
    drawn = ask(world, token)
    assert [item["properties"] for item in drawn["features"]] == [{"risk": index * 10, "cell": f"C{index}"} for index in range(4)]
    assert len(STATE["blob_reads"]) == 1, "The file is read once and then kept for a while."
    assert refused(world, token, user="someone") == (403, "token_invalid")


def test_only_a_file_the_person_can_open_is_drawn(world):
    save_file()
    save_file("elsewhere", conversation="conv-other")
    save_file("report", metadata={"generated_artifact_capability": "analysis"})
    save_file("kml", metadata={"generated_artifact_output_format": "kml"})
    save_file("waiting", metadata={"generated_artifact_approval_state": "pending"})
    save_file("deleted", metadata={"is_deleted": True})
    save_file("linked", workspace_document_id="doc-1")
    path = save_file("broken")
    STATE["blobs"][path] = b"{"
    path = save_file("lost")
    del STATE["blobs"][path]
    world.action.open_map(title="Risk")
    for file_id in ("elsewhere", "report", "kml", "waiting", "deleted", "linked", "lost", "unknown"):
        answer = world.action.add_document_features_to_map(file_id=file_id)
        assert (answer["success"], answer["error_type"]) == (False, "not_found"), file_id
    broken = world.action.add_document_features_to_map(file_id="broken")
    assert "isn't valid GeoJSON" in broken["error"]
    for arguments in ({}, {"document_id": "doc-1", "file_id": FILE_ID}):
        both = world.action.add_document_features_to_map(**arguments)
        assert both["success"] is False and "either the document_id" in both["error"]
    STATE["file_readers"]["conv-personal"] = set()
    outside = world.action.add_document_features_to_map(file_id=FILE_ID)
    assert outside["error_type"] == "not_found"


def test_a_saved_file_too_large_to_draw_says_so(world, monkeypatch):
    save_file()
    world.action.open_map(title="Risk")
    monkeypatch.setattr(world.modules.functions_saved_map_files, "MAX_SAVED_FILE_BYTES", 10)
    large = world.action.add_document_features_to_map(file_id=FILE_ID)
    assert large["error_type"] == "too_large"


def test_a_saved_file_stops_drawing_when_it_is_deleted_or_not_released(world):
    save_file()
    layer = world.layers.build_document_layer("user-1", "", STATE["settings"], file_id=FILE_ID, conversation_id="conv-personal")
    token = world.tokens.create_layer_tile_token(layer, "reader")
    drawn = ask(world, token)
    assert drawn["complete"] is True
    metadata = STATE["saved_files"][FILE_ID]["metadata"]
    for name, value in (("generated_artifact_approval_state", "pending"), ("is_deleted", True)):
        metadata[name] = value
        assert refused(world, token) == (404, "layer_unavailable")
        del metadata[name]
    drawn = ask(world, token)
    assert drawn["complete"] is True
    STATE["saved_files"].clear()
    assert refused(world, token) == (404, "layer_unavailable")


def test_a_map_server_that_cannot_keep_a_saved_file_is_not_sent_one(world, monkeypatch):
    save_file()
    world.action.open_map(title="Risk")
    monkeypatch.setattr(world.modules.functions_shared_maps.MapServerClient, "server_version", lambda _self: (0, 13, 0))
    saved = world.action.add_document_features_to_map(file_id=FILE_ID)
    assert saved["error_type"] == "map_server_outdated"
    uploaded = world.action.add_document_features_to_map("doc-1", layer="roads")
    assert uploaded["success"] is True


def test_the_kept_files_are_bounded(world):
    stores = world.modules.functions_saved_map_files._SavedStores()
    for number in range(20):
        stores.put(number, f"store-{number}", 1)
    assert (stores.get(11), stores.get(12)) == (None, "store-12")
    stores.put("large", "store", 64 * 1024 * 1024)
    assert stores.get(19) is None and stores.get("large") == "store"


def test_the_route_is_signed_in():
    tree = ast.parse((APP_DIR / "route_backend_map_layers.py").read_text(encoding="utf-8"))
    route = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "map_layer_features_api")
    assert [ast.unparse(item).split("(")[0] for item in route.decorator_list] == [
        "bp.route", "swagger_route", "login_required", "user_required",
    ]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
