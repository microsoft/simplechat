#!/usr/bin/env python3
# test_map_server_layers.py
"""
Functional test for imagery layers and basemaps on the shared map server.
Version: 1.0.368
Implemented in: 1.0.368

This test ensures that adding, updating and removing an imagery layer each make one new map version, that an earlier
version shows the layers and basemap it had, that only the basemaps a server offers can be chosen or fetched, and that
SimpleChat's client sends nothing that breaks the layer contract.
"""

import asyncio
import copy
import json
import os
import sys
from pathlib import Path

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import httpx
import pytest

from test_support.map_server_harness import actor_headers, create_map, make_client, make_settings

from mapserver.auth import Actor
from mapserver.engine import MapEngine
from mapserver.map_layer_contract import RASTER_FIELDS
from mapserver.models import AddLayerRequest, CreateMapRequest
from mapserver.settings import Settings, SettingsError
from mapserver.store import InMemoryMapStore
from mapserver.tiles import TileService

CASES = json.loads(
    (Path(__file__).resolve().parent / "test_support" / "map_layer_contract_cases.json").read_text(encoding="utf-8")
)
LAYER = {name: value for name, value in CASES["accepted"][0]["layer"].items() if name != "order"}
HEADERS = actor_headers()


def scene(item, **fields):
    layer = copy.deepcopy(LAYER)
    layer["source"]["item"] = item
    return {**layer, **fields}


def add(client, map_id, layer, headers=HEADERS):
    return client.post(f"/v1/maps/{map_id}/layers", json={"layer": layer}, headers=headers)


def change(client, map_id, layer_id, changes, **body):
    return client.patch(f"/v1/maps/{map_id}/layers/{layer_id}", json={"changes": changes, **body}, headers=HEADERS)


def remove(client, map_id, layer_id, reason="Too cloudy"):
    return client.post(f"/v1/maps/{map_id}/layers/{layer_id}:remove", json={"reason": reason}, headers=HEADERS)


def snapshot(client, map_id, version=None):
    params = {} if version is None else {"as_of_version": version}
    response = client.get(f"/v1/maps/{map_id}/snapshot", params=params, headers=HEADERS)
    assert response.status_code == 200, response.text
    return response.json()


def changes_of(client, map_id):
    return client.get(f"/v1/maps/{map_id}/changes", headers=HEADERS).json()["items"]


def test_each_layer_change_is_one_version_and_earlier_versions_show_what_they_had():
    with make_client() as client:
        map_id = create_map(client, HEADERS)
        added = add(client, map_id, scene("S-1"))
        assert added.status_code == 201, added.text
        assert (added.json()["version"], added.json()["layer"]["id"], added.json()["layer"]["order"]) == (2, "L-0001", 1)
        assert add(client, map_id, scene("S-2", title="Second")).json()["layer"]["order"] == 2

        updated = change(client, map_id, "L-0001", {"opacity": 0.4, "order": 5}, expected_revision=1).json()
        assert (updated["version"], updated["layer"]["revision"], updated["layer"]["opacity"]) == (4, 2, 0.4)
        assert change(client, map_id, "L-0001", {"visible": False}).json()["version"] == 5
        removed = remove(client, map_id, "L-0001").json()
        assert (removed["version"], removed["layer"]["status"], removed["layer"]["remove_reason"]) == (6, "removed", "Too cloudy")

        def shown(version):
            return [(layer["id"], layer["opacity"], layer["visible"]) for layer in snapshot(client, map_id, version)["layers"]]

        assert shown(1) == []
        assert shown(2) == [("L-0001", 0.8, True)]
        assert shown(3) == [("L-0001", 0.8, True), ("L-0002", 0.8, True)]
        assert shown(4) == [("L-0002", 0.8, True), ("L-0001", 0.4, True)], "the order is the one of that version"
        assert shown(5) == [("L-0002", 0.8, True), ("L-0001", 0.4, False)]
        assert shown(6) == shown(None) == [("L-0002", 0.8, True)]

        log = changes_of(client, map_id)
        assert [(item["action"], item["layers_added"], item["layers_updated"], item["layers_removed"]) for item in log] == [
            ("create_map", [], [], []),
            ("add_layer", ["L-0001"], [], []),
            ("add_layer", ["L-0002"], [], []),
            ("update_layer", [], ["L-0001"], []),
            ("update_layer", [], ["L-0001"], []),
            ("remove_layer", [], [], ["L-0001"]),
        ]
        assert (log[1]["labels"], log[3]["note"], log[5]["note"]) == ([LAYER["title"]], "opacity, order", "Too cloudy")
        assert all(item["added"] == item["updated"] == item["retracted"] == [] for item in log)
        assert client.get(f"/v1/maps/{map_id}", headers=HEADERS).json()["layer_count"] == 1


def test_a_snapshot_layer_is_the_contract_and_nothing_a_browser_should_not_have():
    with make_client() as client:
        map_id = create_map(client, HEADERS)
        assert add(client, map_id, scene("S-1")).status_code == 201
        view = snapshot(client, map_id)
        layer = view["layers"][0]
        assert set(layer) == {"id", "created_version", "updated_version", "added_by", *RASTER_FIELDS} - {"acquired_from", "acquired_to"}
        assert {name: layer[name] for name in LAYER} == {**LAYER, "source": {**LAYER["source"], "item": "S-1"}}
        assert (layer["created_version"], layer["updated_version"], layer["added_by"]) == (2, 2, "Test user")
        assert view["summary"] == "No features yet in 1 phase, with 1 imagery layer."
        # With no features the map opens on the imagery.
        west, south, east, north = LAYER["bounds"]
        center = view["view"]["center"]
        assert west < center[0] < east and south < center[1] < north and 6 <= view["view"]["zoom"] <= 10

        listed = client.get(f"/v1/maps/{map_id}/layers", headers=HEADERS).json()
        assert [item["id"] for item in listed["items"]] == ["L-0001"] and listed["version"] == 2


def test_layers_are_checked_limited_and_never_repeated():
    with make_client(make_settings(max_layers=2)) as client:
        map_id = create_map(client, HEADERS)
        for case in CASES["refused"]:
            response = add(client, map_id, case["layer"])
            assert (response.status_code, response.json()["error"]) == (400, "invalid_layer"), case["name"]
        assert snapshot(client, map_id)["version"] == 1, "a refused layer changes nothing"

        assert add(client, map_id, scene("S-1")).json()["version"] == 2
        again = add(client, map_id, scene("S-1", title="Same picture"))
        assert again.json()["unchanged"] is True and again.json()["layer"]["id"] == "L-0001"
        assert add(client, map_id, scene("S-2")).json()["version"] == 3
        full = add(client, map_id, scene("S-3"))
        assert (full.status_code, full.json()["error"]) == (409, "too_many_layers")
        # Removing one makes room, and its ID is never used again.
        made_room = remove(client, map_id, "L-0001")
        assert made_room.status_code == 200
        assert add(client, map_id, scene("S-1")).json()["layer"]["id"] == "L-0003"

        assert change(client, map_id, "L-0002", {"opacity": 0.8}).json()["unchanged"] is True
        for changes in ({}, {"source": LAYER["source"]}, {"opacity": 5}, {"url": "https://evil.example"}):
            assert change(client, map_id, "L-0002", changes).status_code == 400, changes
        stale = change(client, map_id, "L-0002", {"opacity": 0.1}, expected_revision=9)
        assert (stale.status_code, stale.json()["error"]) == (412, "revision_mismatch")
        gone = change(client, map_id, "L-0001", {"opacity": 0.1})
        assert (gone.status_code, gone.json()["error"]) == (409, "layer_removed")
        removed_again = remove(client, map_id, "L-0001")
        assert removed_again.json()["unchanged"] is True
        no_reason = remove(client, map_id, "L-0002", reason=" ")
        assert no_reason.status_code == 400
        for layer_id in ("L-0099", "F-0001", "L-1"):
            assert change(client, map_id, layer_id, {"opacity": 0.1}).status_code == 404, layer_id


def test_layers_follow_the_maps_own_access_rules():
    with make_client() as client:
        map_id = create_map(client, HEADERS)
        add(client, map_id, scene("S-1"))
        reader, outsider = actor_headers(access="read"), actor_headers(scope="group:team-2")
        assert client.get(f"/v1/maps/{map_id}/layers", headers=reader).status_code == 200
        assert client.get(f"/v1/maps/{map_id}/layers", headers=outsider).status_code == 404
        assert add(client, map_id, scene("S-2"), headers=reader).json()["error"] == "read_only"
        assert add(client, map_id, scene("S-2"), headers=outsider).status_code == 404


def test_simultaneous_layers_get_consecutive_versions_and_keep_the_limit():
    async def scenario():
        engine = MapEngine(InMemoryMapStore(), make_settings(max_layers=3))
        actor = Actor(user_id="user-1", display_name="Test", scope="user:user-1", access="write")
        map_id = (await engine.create_map(actor, CreateMapRequest(title="Busy")))["map_id"]
        results = await asyncio.gather(
            *(engine.add_layer(actor, map_id, AddLayerRequest(layer=scene(f"S-{index}"))) for index in range(5)),
            return_exceptions=True,
        )
        return results, await engine.list_layers(actor, map_id)

    results, listed = asyncio.run(scenario())
    added = [result for result in results if isinstance(result, dict)]
    assert sorted(result["version"] for result in added) == [2, 3, 4]
    assert {result.code for result in results if not isinstance(result, dict)} == {"too_many_layers"}
    assert [layer["order"] for layer in listed["items"]] == [1, 2, 3]


def test_the_basemap_is_one_the_server_offers_and_has_a_history():
    with make_client() as client:
        map_id = create_map(client, HEADERS)

        def set_basemap(name):
            return client.patch(f"/v1/maps/{map_id}", json={"basemap": name}, headers=HEADERS)

        assert set_basemap("microsoft.imagery").json()["version"] == 2
        assert set_basemap("none").json()["basemap"] == "none"
        refused = set_basemap("microsoft.terra.main")
        assert (refused.status_code, refused.json()["error"]) == (400, "basemap_unavailable")
        assert client.post("/v1/maps", json={"title": "x", "basemap": "other"}, headers=HEADERS).status_code == 400
        assert [snapshot(client, map_id, version)["tileset_id"] for version in (1, 2, 3)] == [
            "microsoft.base.road", "microsoft.imagery", "none",
        ]
        assert snapshot(client, map_id)["basemaps"] == ["microsoft.base.road", "microsoft.imagery"]


def test_maps_from_before_layers_still_open():
    store = InMemoryMapStore()
    with make_client(store=store) as client:
        map_id = create_map(client, HEADERS)
        document = store._partitions[map_id][map_id]
        for name in ("basemap_history", "layer_seq", "layer_count"):
            document.pop(name)
        store._partitions[map_id]["C-000001"].pop("layers_added")
        document["basemap"] = "microsoft.base.darkgrey"

        old = snapshot(client, map_id)
        assert old["layers"] == [] and old["tileset_id"] == "microsoft.base.road", "a basemap no longer offered shows as the default"
        assert changes_of(client, map_id)[0]["layers_added"] == []
        assert client.patch(f"/v1/maps/{map_id}", json={"basemap": "microsoft.imagery"}, headers=HEADERS).status_code == 200
        assert snapshot(client, map_id, 1)["tileset_id"] == "microsoft.base.road"
        assert snapshot(client, map_id, 2)["tileset_id"] == "microsoft.imagery"
        assert add(client, map_id, scene("S-1")).json()["layer"]["id"] == "L-0001"


def test_only_offered_basemaps_are_fetched():
    asked = []

    def upstream(request):
        asked.append(request.url.params["tilesetId"])
        return httpx.Response(200, content=b"\x89PNG", headers={"content-type": "image/png"})

    settings = make_settings(azure_maps_key="maps-key")
    tiles = TileService(settings, http_client=httpx.AsyncClient(transport=httpx.MockTransport(upstream)))
    with make_client(settings, tile_service=tiles) as client:
        assert client.get("/v1/tiles/microsoft.imagery/1/0/0", headers=HEADERS).status_code == 200
        for name in ("microsoft.weather.radar.main", "none"):
            refused = client.get(f"/v1/tiles/{name}/1/0/0", headers=HEADERS)
            assert (refused.status_code, refused.json()["error"]) == (404, "basemap_unavailable"), name
    assert asked == ["microsoft.imagery"]


def test_settings_list_the_basemaps_and_limit_the_layers():
    local = {"MAP_SERVER_STORE": "memory", "MAP_SERVER_LOCAL_DEV_KEY": "k" * 32}
    assert Settings.from_env(local).basemaps == ("microsoft.base.road", "microsoft.imagery")
    assert Settings.from_env(local).max_layers == Settings.from_env(local).max_vector_layers == 8
    chosen = Settings.from_env({
        **local, "MAP_SERVER_DEFAULT_BASEMAP": "microsoft.base.darkgrey",
        "MAP_SERVER_ALLOWED_BASEMAPS": "microsoft.imagery, none", "MAP_SERVER_MAX_LAYERS": "3",
    })
    assert chosen.basemaps == ("microsoft.base.darkgrey", "microsoft.imagery") and chosen.max_layers == 3
    for bad in ({"MAP_SERVER_ALLOWED_BASEMAPS": "https://evil.example"}, {"MAP_SERVER_MAX_LAYERS": "0"}):
        with pytest.raises(SettingsError):
            Settings.from_env({**local, **bad})


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
