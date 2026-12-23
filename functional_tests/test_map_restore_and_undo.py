#!/usr/bin/env python3
# test_map_restore_and_undo.py
"""
Functional test for restoring a shared map and undoing a change.
Version: 1.0.384
Implemented in: 1.0.384

This test ensures that a restore makes the map exactly what the snapshot of that version shows, features, layers and
basemap alike, that an undo takes back one change and leaves alone what a later change touched, that both are new
changes which never alter what an earlier version shows, and that only people allowed to restore can do either.
"""

import asyncio
import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).resolve().parent))

from test_support.map_server_harness import REPO_ROOT, actor_headers, create_map, make_client, make_settings

from mapserver.auth import Actor
from mapserver.engine import MapEngine
from mapserver.errors import MapServerError
from mapserver.models import AddFeaturesRequest, CreateMapRequest, RetractFeatureRequest, StartPhaseRequest
from mapserver.store import InMemoryMapStore

LAYER = json.loads(
    (REPO_ROOT / "functional_tests" / "test_support" / "map_layer_contract_cases.json").read_text(encoding="utf-8")
)["accepted"][0]["layer"]
WRITER = actor_headers()
OWNER = actor_headers(can_restore=True)
SHAPES = ("markers", "paths", "areas", "layers")
# What a restore is not asked to bring back. Every other part of a feature, layer or basemap has to match.
NOT_COMPARED = ("updated_version",)


def restorable(snapshot):
    """What a map shows that a restore puts back, from a snapshot. Two of these are equal or the restore is wrong."""
    shown = {
        shape: [{name: value for name, value in item.items() if name not in NOT_COMPARED} for item in snapshot[shape]]
        for shape in SHAPES
    }
    return {**shown, "basemap": snapshot["tileset_id"]}


def post(client, path, body=None, headers=OWNER, status=200):
    response = client.post(path, json=body, headers=headers)
    assert response.status_code == status, response.text
    return response.json()


def get(client, map_id, path="/snapshot", **params):
    response = client.get(f"/v1/maps/{map_id}{path}", params=params, headers=WRITER)
    assert response.status_code == 200, response.text
    return response.json()


def apply(client, map_id, *operations):
    return post(client, f"/v1/maps/{map_id}:apply", {"operations": list(operations), "origin": "ask_ai"}, WRITER)


def restore(client, map_id, version, **options):
    return post(client, f"/v1/maps/{map_id}:restore", {"to_version": version}, **options)


def undo(client, map_id, version, **options):
    return post(client, f"/v1/maps/{map_id}/changes/C-{version:06d}:undo", **options)


def place(label, **fields):
    return {"type": "add_feature", "geometry": {"type": "Point", "coordinates": [-122.33, 47.6]}, "label": label, **fields}


def rename(feature_id, label):
    return {"type": "update_feature", "feature_id": feature_id, "changes": {"label": label}}


def retract(feature_id):
    return {"type": "retract_feature", "feature_id": feature_id, "reason": "Closed"}


def add_layer(client, map_id, scene):
    layer = copy.deepcopy(LAYER)
    layer["source"]["item"] = scene
    layer.pop("order", None)
    return post(client, f"/v1/maps/{map_id}/layers", {"layer": layer}, WRITER, 201)["layer"]["id"]


def map_with_a_history(client):
    """A map whose twelve versions use every kind of change there is."""
    map_id = create_map(client, WRITER)
    apply(client, map_id, place("Pier", source={"system": "records", "record_id": "R-1"}), place("Lighthouse"))
    apply(client, map_id, {
        "type": "add_feature", "label": "Walk", "style": {"line_width": 6},
        "geometry": {"type": "LineString", "coordinates": [[-122.33, 47.6], [-122.31, 47.61]]},
    }, {
        "type": "add_feature", "label": "Survey block", "style": {"fill_color": "#ffc107"},
        "geometry": {"type": "Polygon", "coordinates": [[[-122.4, 47.5], [-122.3, 47.5], [-122.3, 47.6], [-122.4, 47.5]]]},
    })
    first = add_layer(client, map_id, "scene-1")
    apply(client, map_id, rename("F-0001", "New pier"), {"type": "set_basemap", "basemap": "microsoft.imagery"})
    second = add_layer(client, map_id, "scene-2")
    apply(client, map_id, {"type": "start_phase", "name": "Recovery"}, place("Depot"), retract("F-0002"))
    apply(client, map_id, {"type": "set_layer_opacity", "layer_id": first, "opacity": 0.3}, {"type": "reorder_layers", "order": [second, first]})
    apply(client, map_id, {"type": "remove_layer", "layer_id": first, "reason": "Cloudy"}, rename("F-0001", "Pier 9"))
    apply(client, map_id, retract("F-0001"), {"type": "update_feature", "feature_id": "F-0003", "changes": {"style": {"color": "#d63384"}}})
    apply(client, map_id, {"type": "set_basemap", "basemap": "none"}, {"type": "set_layer_visibility", "layer_id": second, "visible": False})
    apply(client, map_id, place("Pier again", source={"system": "records", "record_id": "R-1"}))
    assert get(client, map_id)["version"] == 12
    return map_id


def every_version(client, map_id):
    return {version: get(client, map_id, as_of_version=version) for version in range(1, get(client, map_id)["version"] + 1)}


def same_history(client, map_id, before):
    """No earlier version shows anything different, down to when each item last changed."""
    for version, snapshot in before.items():
        now = get(client, map_id, as_of_version=version)
        for name in (*SHAPES, "tileset_id"):
            assert now[name] == snapshot[name], (version, name)


@pytest.mark.parametrize("version", range(1, 13))
def test_restoring_any_version_gives_exactly_that_snapshot(version):
    with make_client() as client:
        map_id = map_with_a_history(client)
        before = every_version(client, map_id)
        result = restore(client, map_id, version)
        after = get(client, map_id)
        assert restorable(after) == restorable(before[version])
        assert result["status"] == "complete" and after["restoring"] is None
        assert result["unchanged"] is (version == 12)
        assert after["version"] == (12 if version == 12 else 13)
        same_history(client, map_id, before)

        # The counts on the map are the ones a fresh count gives.
        counts = get(client, map_id, "")["counts"]
        shown = {"point": len(after["markers"]), "path": len(after["paths"]), "area": len(after["areas"])}
        assert {name: counts[name] for name in shown} == shown and counts["active"] == sum(shown.values())
        assert counts["retracted"] == 6 - counts["active"]
        assert get(client, map_id, "")["layer_count"] == len(after["layers"])
        # A phase started later stays, and the current one doesn't change.
        assert [phase["id"] for phase in after["phases"]] == ["P1", "P2"]


def test_a_restore_is_a_change_that_can_be_restored_past_and_undone():
    with make_client() as client:
        map_id = map_with_a_history(client)
        before = every_version(client, map_id)
        restore(client, map_id, 3)
        change = get(client, map_id, "/changes", since_version=12)["items"][0]
        assert (change["action"], change["to_version"], change["from_version"], change["note"]) == (
            "restore", 3, 12, "Restored to version 3",
        )
        assert (change["part"], change["parts"], change["undoable"]) == (1, 1, True)
        assert change["actor"]["user_id"] == "user-1"
        assert set(change["reactivated"]) == {"F-0001", "F-0002"} and set(change["retracted"]) == {"F-0005", "F-0006"}
        assert change["layers_removed"] == ["L-0002"]

        restore(client, map_id, 9)
        assert restorable(get(client, map_id)) == restorable(before[9])
        undo(client, map_id, 14)
        assert restorable(get(client, map_id)) == restorable(before[3])
        undo(client, map_id, 15)
        assert restorable(get(client, map_id)) == restorable(before[9])
        restore(client, map_id, 12)
        assert restorable(get(client, map_id)) == restorable(before[12])
        same_history(client, map_id, before)

        # A feature that came back is listed as changed since the version before it did.
        listed = get(client, map_id, "/features", since_version=12)["items"]
        assert {item["id"] for item in listed} >= {"F-0005", "F-0006"}


@pytest.mark.parametrize("version", range(2, 13))
def test_undoing_the_latest_change_gives_the_version_before_it(version):
    with make_client() as client:
        map_id = map_with_a_history(client)
        before = every_version(client, map_id)
        restore(client, map_id, version)
        base = get(client, map_id)["version"]
        apply(client, map_id, place("Extra"), {"type": "set_basemap", "basemap": "microsoft.base.road" if before[version]["tileset_id"] != "microsoft.base.road" else "none"})
        result = undo(client, map_id, base + 1)
        assert result["refused"] == [] and result["undoes"] == f"C-{base + 1:06d}"
        assert restorable(get(client, map_id)) == restorable(before[version])


def test_undo_leaves_alone_what_a_later_change_touched():
    with make_client() as client:
        map_id = create_map(client, WRITER)
        apply(client, map_id, place("One"), place("Two"), place("Three"), {"type": "set_basemap", "basemap": "microsoft.imagery"})
        apply(client, map_id, rename("F-0002", "Two, moved"), {"type": "set_basemap", "basemap": "none"})
        result = undo(client, map_id, 2)
        assert [(item["id"], item["code"]) for item in result["refused"]] == [("F-0002", "changed_since"), ("", "changed_since")]
        assert result["refused"][0]["label"] == "Two, moved" and result["counts"] == {"retracted": 2}
        after = get(client, map_id)
        assert [marker["label"] for marker in after["markers"]] == ["Two, moved"] and after["tileset_id"] == "none"
        assert get(client, map_id, "/changes", since_version=3)["items"][0]["refused"] == 2

        # With nothing left to take back, nothing is written.
        again = undo(client, map_id, 2)
        assert (again["unchanged"], again["version"], len(again["refused"])) == (True, 4, 4)


def test_undo_never_repeats_a_source_record_or_overfills_the_map():
    record = {"system": "records", "record_id": "R-1"}
    with make_client(make_settings(max_active_features=2, max_layers=1)) as client:
        map_id = create_map(client, WRITER)
        apply(client, map_id, place("Pier", source=record), place("Depot"))
        apply(client, map_id, retract("F-0001"), retract("F-0002"))
        apply(client, map_id, place("Pier, new record", source=record))
        clash = undo(client, map_id, 3)
        assert [(item["id"], item["code"]) for item in clash["refused"]] == [("F-0001", "already_on_map")]
        assert [marker["label"] for marker in get(client, map_id)["markers"]] == ["Depot", "Pier, new record"]

        apply(client, map_id, retract("F-0002"))
        apply(client, map_id, place("Kiosk"))
        assert [item["code"] for item in undo(client, map_id, 6)["refused"]] == ["limit"]

        layer_id = add_layer(client, map_id, "scene-1")
        removed = apply(client, map_id, {"type": "remove_layer", "layer_id": layer_id, "reason": "Cloudy"})["version"]
        add_layer(client, map_id, "scene-2")
        assert [item["code"] for item in undo(client, map_id, removed)["refused"]] == ["limit"]


def test_a_feature_put_back_keeps_its_source_record():
    record = {"system": "records", "record_id": "R-1"}
    with make_client() as client:
        map_id = create_map(client, WRITER)
        apply(client, map_id, place("Pier", source=record))
        apply(client, map_id, rename("F-0001", "New pier"))
        restore(client, map_id, 2)
        repeated = post(client, f"/v1/maps/{map_id}/features:batch", {
            "features": [{"latitude": 47.6, "longitude": -122.33, "label": "Pier", "source": record}],
        }, WRITER)
        assert [item["id"] for item in repeated["skipped"]] == ["F-0001"] and repeated["added"] == []


def test_changes_say_whether_they_can_be_undone():
    with make_client() as client:
        map_id = map_with_a_history(client)
        client.patch(f"/v1/maps/{map_id}", json={"title": "Harbour"}, headers=WRITER)
        client.patch(f"/v1/maps/{map_id}/phases/P1", json={"name": "Before"}, headers=WRITER)
        client.patch(f"/v1/maps/{map_id}", json={"basemap": "microsoft.imagery"}, headers=WRITER)
        undoable = {item["version"]: item["undoable"] for item in get(client, map_id, "/changes")["items"]}
        assert undoable == {1: False, **{version: True for version in range(2, 13)}, 13: False, 14: False, 15: True}
        for version in (1, 13, 14):
            assert undo(client, map_id, version, status=409)["error"] == "not_undoable"
        undo(client, map_id, 15)
        assert get(client, map_id)["tileset_id"] == "none"
        assert undo(client, map_id, 99, status=404)["error"] == "change_not_found"
        bad = client.post(f"/v1/maps/{map_id}/changes/F-0001:undo", headers=OWNER)
        assert bad.status_code == 404


def test_only_someone_allowed_to_restore_can():
    with make_client() as client:
        map_id = map_with_a_history(client)
        before = get(client, map_id)
        for headers, code in (
            (WRITER, "restore_not_allowed"),
            (actor_headers(access="read", can_restore=True), "read_only"),
            (actor_headers(via="share", can_restore=True), "read_only"),
            (actor_headers(via="system", can_restore=True), "read_only"),
        ):
            assert restore(client, map_id, 3, headers=headers, status=403)["error"] == code
            assert undo(client, map_id, 12, headers=headers, status=403)["error"] == code
        restore(client, map_id, 3, headers=actor_headers(scope="group:team-2", can_restore=True), status=404)
        for version in (0, 13):
            restore(client, map_id, version, status=400)
        assert get(client, map_id) == before

        etag = get(client, map_id, "")["etag"]
        apply(client, map_id, place("Newer"))
        stale = client.post(f"/v1/maps/{map_id}:restore", json={"to_version": 3}, headers={**OWNER, "If-Match": etag})
        assert stale.status_code == 412
        client.post(f"/v1/maps/{map_id}:archive", headers=WRITER)
        assert restore(client, map_id, 3, status=409)["error"] == "map_archived"
        assert undo(client, map_id, 12, status=409)["error"] == "map_archived"


# --- More than one batch --------------------------------------------------------------------------

ACTOR = Actor(user_id="user-1", scope="group:team-1", access="write", can_restore=True)


async def large_map(engine, count=120):
    created = await engine.create_map(ACTOR, CreateMapRequest(title="Large"))
    map_id = created["map_id"]
    for start in range(0, count, 40):
        await engine.add_features(ACTOR, map_id, AddFeaturesRequest(
            features=[{"latitude": 47.6, "longitude": -122.3, "label": f"Place {n}"} for n in range(start, start + 40)],
        ))
    full = (await engine.get_map(ACTOR, map_id))["version"]
    for number in range(1, 41):
        await engine.apply_operations(ACTOR, map_id, _operations([rename(f"F-{number:04d}", f"New {number}")]))
    await engine.apply_operations(ACTOR, map_id, _operations([retract(f"F-{number:04d}") for number in range(41, 81)]))
    await engine.apply_operations(ACTOR, map_id, _operations([retract(f"F-{number:04d}") for number in range(81, 121)]))
    return map_id, full


def _operations(operations):
    from mapserver.models import ApplyOperationsRequest
    return ApplyOperationsRequest(operations=operations)


def test_a_large_restore_takes_several_changes_that_belong_together():
    async def run():
        engine = MapEngine(InMemoryMapStore(), make_settings())
        map_id, full = await large_map(engine)
        wanted = restorable(await engine.snapshot(ACTOR, map_id, as_of_version=full))
        changed = await engine.snapshot(ACTOR, map_id)
        result = await engine.restore_map(ACTOR, map_id, full)
        assert result["status"] == "complete" and result["counts"] == {"updated": 40, "reactivated": 80}
        after = await engine.snapshot(ACTOR, map_id)
        assert restorable(after) == wanted and after["restoring"] is None

        parts = (await engine.list_changes(ACTOR, map_id, since_version=changed["version"]))["items"]
        assert [(item["part"], item["parts"]) for item in parts] == [(1, 2), (2, 2)]
        assert len({item["operation_id"] for item in parts}) == 1
        # Undoing either part takes back the whole restore.
        await engine.undo_change(ACTOR, map_id, parts[1]["id"])
        assert restorable(await engine.snapshot(ACTOR, map_id)) == restorable(changed)
    asyncio.run(run())


@pytest.mark.parametrize("action", ["restore", "undo"])
def test_a_stopped_restore_or_undo_holds_the_map_and_carries_on(action):
    async def run():
        store = InMemoryMapStore()
        engine = MapEngine(store, make_settings())
        map_id, full = await large_map(engine)
        changed = await engine.snapshot(ACTOR, map_id)
        slow = MapEngine(store, make_settings(), rewind_seconds=0)
        if action == "restore":
            wanted = restorable(await engine.snapshot(ACTOR, map_id, as_of_version=full))

            def go(runner):
                return runner.restore_map(ACTOR, map_id, full)
        else:
            await engine.restore_map(ACTOR, map_id, full)
            wanted = restorable(changed)
            change_id = f"C-{changed['version'] + 1:06d}"

            def go(runner):
                return runner.undo_change(ACTOR, map_id, change_id)

        started = await go(slow)
        assert started["status"] == "in_progress"
        half_way = await engine.snapshot(ACTOR, map_id)
        assert half_way["restoring"]["action"] == action and restorable(half_way) != wanted
        for refused in (
            engine.start_phase(ACTOR, map_id, StartPhaseRequest(name="Next")),
            engine.retract_feature(ACTOR, map_id, "F-0001", RetractFeatureRequest(reason="x")),
            engine.restore_map(ACTOR, map_id, 1),
            engine.undo_change(ACTOR, map_id, "C-000002"),
        ):
            with pytest.raises(MapServerError) as error:
                await refused
            assert error.value.code == "map_restoring"

        done = await go(slow)
        while done["status"] == "in_progress":
            done = await go(slow)
        assert done["refused"] == []
        after = await engine.snapshot(ACTOR, map_id)
        assert restorable(after) == wanted and after["restoring"] is None
        await engine.start_phase(ACTOR, map_id, StartPhaseRequest(name="Next"))
    asyncio.run(run())


def test_a_half_restored_map_can_still_be_deleted():
    async def run():
        store = InMemoryMapStore()
        map_id, full = await large_map(MapEngine(store, make_settings()))
        slow = MapEngine(store, make_settings(), rewind_seconds=0)
        assert (await slow.restore_map(ACTOR, map_id, full))["status"] == "in_progress"
        view = await slow.archive_map(ACTOR, map_id)
        assert view["archived"] is True and view["restoring"] is None
    asyncio.run(run())


def test_a_change_that_lands_first_is_taken_into_account():
    class LateWriter(InMemoryMapStore):
        """Lets another person's change in just before the restore's first batch is saved."""

        late = None

        async def commit(self, map_id, map_doc, expected_etag, creates, replaces):
            if self.late:
                late, self.late = self.late, None
                await late()
            return await super().commit(map_id, map_doc, expected_etag, creates, replaces)

    async def run():
        store = LateWriter()
        engine = MapEngine(store, make_settings())
        map_id = (await engine.create_map(ACTOR, CreateMapRequest(title="Busy")))["map_id"]
        await engine.apply_operations(ACTOR, map_id, _operations([place("One")]))
        await engine.apply_operations(ACTOR, map_id, _operations([place("Two")]))
        store.late = lambda: engine.apply_operations(ACTOR, map_id, _operations([place("Three")]))
        result = await engine.restore_map(ACTOR, map_id, 2)
        assert result["version"] == 5 and result["counts"] == {"retracted": 2}
        assert [marker["label"] for marker in (await engine.snapshot(ACTOR, map_id))["markers"]] == ["One"]
    asyncio.run(run())


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
