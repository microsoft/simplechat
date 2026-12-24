#!/usr/bin/env python3
# test_shared_map_export.py
"""
Functional test for downloading a shared map as GeoJSON or KML.
Version: 1.0.478
Implemented in: 1.0.449

This test ensures that a map exports as valid GeoJSON and KML at its current and earlier versions, that a
file says what it leaves out, that text from an agent stays text in every tool, that nobody's name is in
a file, that SimpleChat's route lets a person download only what they can open, and that an agent's
export_map saves the same file in the conversation.
"""

import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest
from flask import Blueprint, Flask

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "application" / "single_app"), str(ROOT / "functional_tests")]

from functions_geojson import validate_geojson  # noqa: E402
from test_support.map_server_harness import actor_headers, create_map, make_client  # noqa: E402
from test_support.shared_map_harness import (  # noqa: E402
    GROUP_CONVERSATION, PERSONAL_CONVERSATION, STATE, connect, map_action, points, reset_state, shared_map_modules,
)
from mapserver import export  # noqa: E402

KML = {"k": "http://www.opengis.net/kml/2.2"}
HOSTILE = '<img src="https://evil.example/x.png" onerror=alert(1)> & "quoted"'
POINT = {
    "latitude": 40.7393, "longitude": -73.9368, "label": "Gate", "category": "Location",
    "description": "Entry recorded by the gate log.", "observed_at": "2026-10-04T06:36:00-04:00",
    "source": {"system": "records", "record_id": "R-1", "url": "https://records.example/1"},
    "image_url": "https://photos.example/still.png", "image_caption": "Gate camera",
    "fields": {"Unit": "214", "category": "Storage"},
}
PATH = {"kind": "path", "coordinates": [[-73.95, 40.73], [-73.94, 40.74]], "label": "Route", "color": "#ff8800"}
AREA = {
    "geometry": {"type": "Polygon", "coordinates": [[[-73.9, 40.7], [-73.8, 40.7], [-73.8, 40.8]]]}, "label": "Search area",
}


@pytest.fixture
def server():
    with make_client() as client:
        headers = actor_headers(display_name="Ada Example")
        map_id = create_map(client, headers, title="Harbour: survey #1")

        def add(*features):
            response = client.post(f"/v1/maps/{map_id}/features:batch", json={"features": list(features)}, headers=headers)
            assert response.status_code == 200, response.text
            return response.json()

        def fetch(file_format="geojson", **params):
            return client.get(f"/v1/maps/{map_id}/export", params={"format": file_format, **params}, headers=headers)

        yield SimpleNamespace(client=client, headers=headers, map_id=map_id, add=add, fetch=fetch)


def labels(response):
    return [feature["properties"]["label"] for feature in response.json()["features"]]


def test_geojson_holds_what_the_map_says_about_each_feature(server):
    server.add(POINT, PATH, AREA)
    response = server.fetch()
    assert response.status_code == 200 and response.headers["content-type"].startswith("application/geo+json")
    assert response.headers["content-disposition"] == 'attachment; filename="Harbour-survey-1-v2.geojson"'
    document = response.json()
    assert validate_geojson(document) == "FeatureCollection"
    gate, route, area = document["features"]
    assert gate["geometry"] == {"type": "Point", "coordinates": [-73.9368, 40.7393]}
    assert gate["properties"] == {
        "id": gate["id"], "label": "Gate", "category": "location", "description": "Entry recorded by the gate log.",
        "observed_at": "2026-10-04T06:36:00-04:00", "phase_id": "P1", "phase": gate["properties"]["phase"], "status": "active",
        "source_system": "records", "source_record_id": "R-1", "source_url": "https://records.example/1",
        "Unit": "214", "field: category": "Storage",
    }
    assert route["geometry"]["type"] == "LineString"
    assert area["geometry"]["coordinates"][0][0] == area["geometry"]["coordinates"][0][-1]
    assert "Ada Example" not in response.text and "photos.example" not in response.text
    about = document["simplechat"]
    assert (about["version"], about["feature_count"], about["left_out_photos"]) == (2, 3, 1)
    assert "Photos left out: 1." in about["note"]


def test_an_earlier_version_and_chosen_phases(server):
    first = server.add(POINT)["version"]
    server.client.post(f"/v1/maps/{server.map_id}/phases", json={"name": "Follow-up"}, headers=server.headers)
    server.add(PATH)
    gate = server.fetch().json()["features"][0]["id"]
    changed = server.client.patch(
        f"/v1/maps/{server.map_id}/features/{gate}", json={"changes": {"label": "Main gate"}}, headers=server.headers,
    )
    assert changed.status_code == 200, changed.text
    assert labels(server.fetch()) == ["Main gate", "Route"]
    assert labels(server.fetch(as_of_version=first)) == ["Gate"]
    only = server.fetch(phases="P2")
    assert labels(only) == ["Route"] and only.json()["simplechat"]["phases"] == ["P2"]
    assert "Only these phases: P2." in only.json()["simplechat"]["note"]
    assert server.fetch(as_of_version=99).status_code == 400


def test_a_retracted_feature_is_left_out_unless_asked_for(server):
    before = server.add(POINT, PATH)["version"]
    gate = server.fetch().json()["features"][0]["id"]
    gone = server.client.post(
        f"/v1/maps/{server.map_id}/features/{gate}:retract", json={"reason": "Wrong gate"}, headers=server.headers,
    )
    assert gone.status_code == 200, gone.text
    assert labels(server.fetch()) == ["Route"]
    marked = {item["properties"]["label"]: item["properties"]["status"] for item in server.fetch(include_retracted="true").json()["features"]}
    assert marked == {"Gate": "retracted", "Route": "active"}
    earlier = server.fetch(as_of_version=before, include_retracted="true").json()["features"]
    assert {item["properties"]["status"] for item in earlier} == {"active"}


def test_a_feature_that_was_away_and_came_back_is_exported_as_each_version_had_it(server):
    """Restoring a version puts a feature back. The versions in between still export without it."""
    owner = actor_headers(can_restore=True)
    first = server.add({**POINT, "label": "Gate"}, PATH)["version"]
    gate = server.fetch().json()["features"][0]["id"]
    path = f"/v1/maps/{server.map_id}"
    renamed = server.client.patch(f"{path}/features/{gate}", json={"changes": {"label": "Main gate"}}, headers=server.headers)
    away = server.client.post(f"{path}/features/{gate}:retract", json={"reason": "Closed"}, headers=server.headers)
    back = server.client.post(f"{path}:restore", json={"to_version": first}, headers=owner)
    assert (renamed.status_code, away.status_code, back.status_code) == (200, 200, 200), back.text

    def exported(version, **params):
        features = server.fetch(as_of_version=version, **params).json()["features"]
        shown = {item["properties"]["label"]: item["properties"]["status"] for item in features}
        root = ElementTree.fromstring(server.fetch("kml", as_of_version=version, **params).content)
        assert [mark.text for mark in root.findall(".//k:Placemark/k:name", KML)] == list(shown)
        if not params:
            snapshot = server.client.get(f"{path}/snapshot", params={"as_of_version": version}, headers=server.headers).json()
            assert sorted(shown) == sorted(item["label"] for shape in ("markers", "paths", "areas") for item in snapshot[shape])
        return shown

    assert exported(first) == {"Gate": "active", "Route": "active"}
    assert exported(first + 1) == {"Main gate": "active", "Route": "active"}
    assert exported(first + 2) == {"Route": "active"}
    assert exported(first + 2, include_retracted="true") == {"Main gate": "retracted", "Route": "active"}
    assert exported(first + 3) == {"Gate": "active", "Route": "active"}
    assert exported(first + 3, include_retracted="true") == {"Gate": "active", "Route": "active"}


def test_kml_opens_and_holds_the_same_features(server):
    server.add(POINT, PATH, AREA)
    response = server.fetch("kml")
    assert response.headers["content-type"].startswith("application/vnd.google-earth.kml+xml")
    root = ElementTree.fromstring(response.content)
    assert root.tag == "{http://www.opengis.net/kml/2.2}kml"
    folder = root.find("k:Document/k:Folder", KML)
    names = [mark.findtext("k:name", namespaces=KML) for mark in folder.findall("k:Placemark", KML)]
    assert names == ["Gate", "Route", "Search area"]
    gate, route, area = folder.findall("k:Placemark", KML)
    assert gate.findtext("k:Point/k:coordinates", namespaces=KML) == "-73.9368,40.7393"
    assert gate.findtext("k:TimeStamp/k:when", namespaces=KML) == "2026-10-04T06:36:00-04:00"
    data = {item.get("name"): item.findtext("k:value", namespaces=KML) for item in gate.findall("k:ExtendedData/k:Data", KML)}
    assert data["Unit"] == "214" and data["field: category"] == "Storage"
    # KML writes a colour as alpha, blue, green, red.
    assert route.findtext("k:Style/k:LineStyle/k:color", namespaces=KML) == "ff0088ff"
    assert len(area.findtext("k:Polygon/k:outerBoundaryIs/k:LinearRing/k:coordinates", namespaces=KML).split()) == 4


def test_text_from_an_agent_stays_text_and_a_file_opens_nothing(server):
    server.add({
        "latitude": 1, "longitude": 2, "label": HOSTILE, "description": f"{HOSTILE}\x07 ]]>", "fields": {HOSTILE[:50]: HOSTILE},
    })
    assert server.fetch().json()["features"][0]["properties"]["label"] == HOSTILE
    content = server.fetch("kml").content.decode("utf-8")
    root = ElementTree.fromstring(content)
    tags = {element.tag.split("}")[1] for element in root.iter()}
    assert not tags & {"href", "NetworkLink", "Icon", "GroundOverlay", "ScreenOverlay", "Link", "img"}
    mark = root.find(".//k:Placemark", KML)
    assert mark.findtext("k:name", namespaces=KML) == HOSTILE
    # A tool draws the balloon as HTML, so there the text must be escaped once more.
    balloon = mark.findtext("k:description", namespaces=KML)
    assert "<img" not in balloon and "&lt;img" in balloon and "\x07" not in balloon
    assert mark.findtext("k:Style/k:BalloonStyle/k:text", namespaces=KML) == "$[description]"


def test_a_file_names_the_layers_it_leaves_out(server):
    about = {
        "title": "T", "version": 3, "exported_at": "2026-12-22T00:00:00Z", "phases": [], "includes_retracted": True,
        "left_out_layers": ["Sentinel-2, 24 Aug 2026"], "left_out_photos": 0,
    }
    note = export.about_text(about)
    assert "Layers left out: Sentinel-2, 24 Aug 2026." in note and "Retracted features are included" in note
    assert note.replace(" ", "")[:10] in export.to_kml([], about).decode("utf-8").replace(" ", "")


@pytest.mark.parametrize("value, expected", [
    ("#0d6efd", "fffd6e0d"), ("#f80", "ff0088ff"), ("#0d6efd80", "80fd6e0d"), ("rgba(13, 110, 253, 0.20)", "33fd6e0d"),
    ("rgb(1,2,3)", "ff030201"), ("rgb(999,0,0)", "none"), ("teal", "none"), ("rgba(1,2,3,1.2.3)", "none"), (None, "none"),
])
def test_colours(value, expected):
    assert export.kml_color(value, "none") == expected


def test_file_names_are_plain():
    assert export.file_stem("../../etc/passwd", 3) == "etc-passwd-v3"
    assert export.file_stem("港の地図", 1) == "map-v1"
    assert len(export.file_stem("x" * 160, 12)) == 64


def test_bad_requests_and_other_peoples_maps_are_refused(server):
    server.add(POINT)
    for params in ({"format": "shp"}, {"format": ""}, {"phases": "all"}):
        response = server.client.get(
            f"/v1/maps/{server.map_id}/export", params={"format": "geojson", **params}, headers=server.headers,
        )
        assert response.status_code in (400, 422), params
    outsider = server.client.get(
        f"/v1/maps/{server.map_id}/export", params={"format": "geojson"}, headers=actor_headers(scope="group:other"),
    )
    assert outsider.status_code == 404
    assert server.client.get(f"/v1/maps/{server.map_id}/export", params={"format": "geojson"}).status_code == 401


def test_a_map_too_large_to_export_says_so(server, monkeypatch):
    monkeypatch.setattr("mapserver.engine.MAX_EXPORT_POSITIONS", 3)
    server.add(PATH, AREA)
    refused = server.fetch()
    assert refused.status_code == 400 and refused.json()["error"] == "export_too_large"
    assert "fewer phases" in refused.json()["message"]


# ---------------------------------------------------------------------------
# SimpleChat's route
# ---------------------------------------------------------------------------

@pytest.fixture
def site(monkeypatch):
    reset_state()
    with make_client() as map_server, shared_map_modules() as modules:
        session = connect(modules, map_server)
        modules.functions_shared_maps._SERVER_VERSIONS._versions.clear()
        action = map_action(modules, session)
        opened = action.open_map(title="Harbour survey")
        assert opened["success"] is True, opened
        assert action.add_to_map(features_json=json.dumps(points(2)))["success"] is True
        # Sign-in is the decorators' work, which test_shared_map_server_integration.py pins.
        authentication = sys.modules["functions_authentication"]
        authentication.get_current_user_id = lambda: STATE["identity"][0]
        authentication.login_required = authentication.user_required = lambda function: function
        monkeypatch.setitem(sys.modules, "swagger_wrapper", SimpleNamespace(
            get_auth_security=lambda: None, swagger_route=lambda **_options: lambda function: function,
        ))
        # The other routes in the module use these. A download uses none of them.
        for name, used in {
            "functions_map_assist": ("ask_about_map", "may_ask"),
            "functions_map_history": ("may_restore", "restore_map_version", "undo_map_change"),
            "functions_map_layers": ("add_tile_tokens",),
            "functions_model_connection_requests": ("MODEL_UNAVAILABLE_MESSAGE", "read_model_selection"),
        }.items():
            monkeypatch.setitem(sys.modules, name, SimpleNamespace(**dict.fromkeys(used)))
        sys.modules.pop("route_backend_shared_maps", None)
        routes = importlib.import_module("route_backend_shared_maps")
        app, blueprint = Flask(__name__), Blueprint("maps", __name__)
        routes.register_route_backend_shared_maps(blueprint)
        app.register_blueprint(blueprint)
        routes.MapServerClient = modules.functions_map_artifacts.MapServerClient
        yield SimpleNamespace(
            http=app.test_client(), modules=modules, routes=routes, action=action,
            url=f"/api/shared-maps/{opened['shared_map']['map_id']}/export",
        )
        sys.modules.pop("route_backend_shared_maps", None)


def test_a_person_downloads_a_map_they_can_open(site):
    response = site.http.get(site.url, query_string={"conversation_id": PERSONAL_CONVERSATION, "format": "geojson"})
    assert response.status_code == 200, response.get_data(as_text=True)
    assert response.headers["Content-Disposition"] == 'attachment; filename="Harbour-survey-v2.geojson"'
    assert response.headers["X-Content-Type-Options"] == "nosniff" and response.headers["Cache-Control"] == "no-store"
    assert [item["properties"]["label"] for item in response.get_json(force=True)["features"]] == ["Stop 0", "Stop 1"]
    kml = site.http.get(site.url, query_string={"conversation_id": PERSONAL_CONVERSATION, "format": "kml", "as_of_version": 1})
    assert kml.mimetype == "application/vnd.google-earth.kml+xml" and b"<Placemark>" not in kml.data


def test_an_agent_saves_the_map_as_a_file_in_the_conversation(site, monkeypatch):
    functions = site.modules.functions_shared_map_action
    saved = []

    def save(action, function, **options):
        saved.append((function, options))
        return {"file_name": options["file_name"], "artifact_message_id": "file-1"}

    monkeypatch.setattr(functions, "save_action_file", save)
    result = site.action.export_map(file_format="KML", phases=" P1 ")
    assert result["success"] is True, result
    assert (result["file_name"], result["version"]) == ("Harbour-survey-v2.kml", 2)
    assert result["generated_file"]["artifact_message_id"] == "file-1" and "layers" in result["left_out"]
    function, options = saved[0]
    assert function == "export_map" and options["content"].startswith(b"<?xml")
    assert (options["user_id"], options["conversation_id"]) == ("user-1", PERSONAL_CONVERSATION)
    # The same version is the same file, though the export states when it was made.
    site.action.export_map(file_format="kml", phases="P1")
    assert saved[1][1]["identity"] == options["identity"]
    site.action.add_to_map(features_json=json.dumps(points(3)))
    site.action.export_map(file_format="kml", phases="P1")
    assert saved[2][1]["identity"] != options["identity"]

    unknown = site.action.export_map(file_format="shp")
    assert unknown["error_type"] == "invalid_request"
    monkeypatch.setattr(functions, "save_action_file", lambda *args, **kwargs: (_ for _ in ()).throw(
        functions.ActionFileError("This step may not save a file.")
    ))
    refused = site.action.export_map()
    assert refused["error"] == "This step may not save a file."


def test_the_route_refuses_what_it_cannot_check(site):
    asked = {"conversation_id": PERSONAL_CONVERSATION, "format": "geojson"}
    for change, status in (
        ({"format": "shp"}, 400), ({"format": None}, 400), ({"phases": "P1;P2"}, 400), ({"as_of_version": "x"}, 400),
        ({"conversation_id": None}, 400), ({"conversation_id": "conv-missing"}, 404), ({"conversation_id": GROUP_CONVERSATION}, 404),
    ):
        query = {key: value for key, value in {**asked, **change}.items() if value is not None}
        assert site.http.get(site.url, query_string=query).status_code == status, change
    STATE["identity"] = ("user-9", PERSONAL_CONVERSATION)
    assert site.http.get(site.url, query_string=asked).status_code == 404


def test_a_reader_whose_access_ended_gets_no_later_version_or_title(site, monkeypatch):
    actor = site.modules.functions_shared_maps.resolve_map_actor("user-1", PERSONAL_CONVERSATION)
    access = site.modules.functions_map_artifacts.MapAccess(
        actor=actor, via="conversation", owner_scope=actor.scope, live=False, pinned_version=1, frozen_title="Old title",
    )
    monkeypatch.setattr(site.routes, "resolve_map_access", lambda *_args, **_options: access)
    for asked in ({}, {"as_of_version": 2}):
        response = site.http.get(site.url, query_string={"conversation_id": PERSONAL_CONVERSATION, "format": "geojson", **asked})
        document = response.get_json(force=True)
        assert (document["name"], document["simplechat"]["version"], document["features"]) == ("Old title", 1, [])
        assert "Harbour" not in response.get_data(as_text=True)


def test_an_older_map_server_is_named_as_the_cause(site, monkeypatch):
    monkeypatch.setattr(site.modules.functions_shared_maps.MapServerClient, "server_version", lambda _self: (0, 8, 0))
    response = site.http.get(site.url, query_string={"conversation_id": PERSONAL_CONVERSATION, "format": "geojson"})
    assert response.status_code == 503 and "updates the shared map server" in response.get_json()["error"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
