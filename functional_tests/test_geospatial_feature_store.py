#!/usr/bin/env python3
# test_geospatial_feature_store.py
"""
Functional test for reading the features of an uploaded map file.
Version: 1.0.387
Implemented in: 1.0.387

This test ensures that upload keeps a map file's features in a form that is read a part at a time, that
features are found, counted and ranked correctly by place and property, that a person reads only a file
they have access to, and that a file whose features were not kept gets an answer that says so.
"""

import json
import math
import random
import sys
import tracemalloc
import types
from pathlib import Path

import pytest
from azure.core.exceptions import ResourceNotFoundError
from azure.cosmos._cosmos_responses import CosmosDict

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path[:0] = [str(APP), str(ROOT / "functional_tests")]

import functions_geospatial_operations as spatial  # noqa: E402
import functions_geospatial_store as stores  # noqa: E402
from functions_geospatial_convert import convert_vector_file  # noqa: E402
from test_support.app_source import run_definitions  # noqa: E402
from test_support.map_files import KML  # noqa: E402


def square(west, south, size=0.01):
    return {"type": "Polygon", "coordinates": [[
        [west, south], [west + size, south], [west + size, south + size], [west, south + size], [west, south],
    ]]}


def feature(geometry, layer="parcels", **properties):
    return {"type": "Feature", "layer": layer, "geometry": geometry, "properties": properties}


# A row of ten squares going east from -122, then a road, a well and a record with no place.
FEATURES = [
    feature(square(-122 + index * 0.02, 47), number=index, priority="High" if index < 3 else "Low", acres=index * 1.5)
    for index in range(10)
] + [
    feature({"type": "LineString", "coordinates": [[-122, 47.05], [-121.8, 47.05]]}, "roads", name="Ridge Road"),
    feature({"type": "Point", "coordinates": [-121.5, 47.5]}, "wells", name="Well 7", priority=None),
    feature(None, "parcels", number=99, priority="High"),
]
WEST_THREE = {"type": "Polygon", "coordinates": [[[-122.01, 46.99], [-121.945, 46.99], [-121.945, 47.02], [-122.01, 47.02], [-122.01, 46.99]]]}


class Reads:
    """The features file in memory, and every range that was asked for."""

    def __init__(self, path):
        self.data, self.ranges = Path(path).read_bytes(), []

    def __call__(self, offset, length):
        self.ranges.append((offset, length))
        return self.data[offset:offset + length]


def open_store(data, directory):
    files = stores.build_feature_store(data, str(directory))
    reads = Reads(files.features_path)
    return stores.FeatureStore(Path(files.index_path).read_bytes(), reads), reads, files


def read_geometry(value, name):
    return spatial.parse_geometry(value, name).shape


@pytest.fixture
def queries(monkeypatch):
    """The query module, with the application's storage and access replaced."""
    held = types.SimpleNamespace(context=None, blobs={}, checked=[], users=[], refuse=None)

    class Blob:
        def __init__(self, path):
            self.path = path

        def download_blob(self, offset=0, length=None):
            if self.path not in held.blobs:
                raise ResourceNotFoundError("gone")
            data = held.blobs[self.path]
            return types.SimpleNamespace(readall=lambda: data[offset:] if length is None else data[offset:offset + length])

    class Service:
        def get_container_client(self, _name):
            return types.SimpleNamespace(get_blob_client=Blob)

    def resolve(document_id, user_id, **_options):
        held.users.append(user_id)
        return held.context if held.context and held.context["document"]["id"] == document_id else None

    def check(container, path, user_id, *, document_resolver=None):
        held.checked.append((container, path, user_id))
        held.resolver = document_resolver
        if held.refuse:
            raise held.refuse

    for name, members in {
        "config": {"CLIENTS": {"storage_account_office_docs_client": Service()}},
        "content_screening": {}, "content_screening.access": {"assert_blob_available": check},
        "functions_document_locations": {
            "get_document_blob_storage_info": lambda document, prefer_archived=False: (
                "user-documents", document["archived_blob_path"] if prefer_archived else document["blob_path"],
            ),
        },
        "functions_search_service": {"resolve_document_context": resolve},
    }.items():
        module = types.ModuleType(name)
        module.__path__ = []
        vars(module).update(members)
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.delitem(sys.modules, "functions_geospatial_features", raising=False)
    import functions_geospatial_features as module

    module.held = held
    yield module
    sys.modules.pop("functions_geospatial_features", None)


@pytest.fixture
def opened(tmp_path):
    return open_store({"type": "FeatureCollection", "features": FEATURES}, tmp_path)


def numbers(result):
    return [item["feature"] for item in result["features"]]


def find(queries, store, filter_value=None, **options):
    return queries.find_features(store, filter_value, read_geometry, **{"limit": 50, **options})


# ---------------------------------------------------------------------------
# What is kept
# ---------------------------------------------------------------------------

def test_the_index_describes_the_file(opened):
    store, reads, files = opened
    assert store.feature_count == files.feature_count == 13
    assert [(layer["key"], layer["name"], layer["feature_count"]) for layer in store.layers] == [
        ("l0", "parcels", 11), ("l1", "roads", 1), ("l2", "wells", 1),
    ]
    properties = {item["name"]: item for item in store.properties}
    assert properties["priority"]["values"] == ["High", "Low"] and properties["priority"]["kind"] == "text"
    assert (properties["acres"]["minimum"], properties["acres"]["maximum"]) == (0, 13.5)
    assert store.areas[0] == pytest.approx(spatial.measure_geometry(read_geometry(square(-122, 47), "g"))["area"]["value"], abs=0.01)
    assert reads.ranges == [], "describing a file must not read its features"


def test_a_feature_is_read_back_as_it_was(opened):
    store, _reads, _files = opened
    read = dict(item for batch in store.features(range(13)) for item in batch)
    assert [read[number] for number in range(13)] == FEATURES


def test_only_the_lines_asked_for_are_read(tmp_path, monkeypatch):
    monkeypatch.setattr(stores, "READ_GAP_BYTES", 1000)
    data = {"type": "FeatureCollection", "features": [feature(square(-122, 47), number=index, text="x" * 400) for index in range(500)]}
    store, reads, files = open_store(data, tmp_path)
    found = [item for batch in store.features([3, 4, 480]) for item in batch]
    assert [number for number, _feature in found] == [3, 4, 480]
    assert len(reads.ranges) == 2 and sum(length for _offset, length in reads.ranges) < files.bytes / 50


def test_every_map_format_is_kept(tmp_path):
    point = tmp_path / "points.geojson"
    point.write_text('{"type": "Point", "coordinates": [10, 20, 5]}', encoding="utf-8")
    kml = tmp_path / "places.kml"
    kml.write_text(KML.format("<Placemark><name>A</name><Point><coordinates>10,20</coordinates></Point></Placemark>"), encoding="utf-8")
    for path in (point, kml):
        data, _details = convert_vector_file(str(path), path.name)
        folder = tmp_path / path.stem
        folder.mkdir()
        store, _reads, _files = open_store(data, folder)
        assert store.feature_count == 1 and store.bounds[0].tolist() == [10, 20, 10, 20]


def test_shapes_that_are_not_valid_or_cross_the_map_edge_are_kept_with_what_is_true_of_them(tmp_path):
    bow_tie = {"type": "Polygon", "coordinates": [[[0, 0], [1, 1], [1, 0], [0, 1], [0, 0]]]}
    crossing = {"type": "Polygon", "coordinates": [[[179, 10], [-179, 10], [-179, 11], [179, 11], [179, 10]]]}
    long_edge = {"type": "LineString", "coordinates": [[-120, 45], [-90, 45]]}
    collection = {"type": "GeometryCollection", "geometries": [square(5, 5), {"type": "Point", "coordinates": [6, 6]}]}
    store, _reads, _files = open_store(
        {"type": "FeatureCollection", "features": [feature(item) for item in (bow_tie, crossing, long_edge, collection)]}, tmp_path,
    )
    assert store.valid.tolist() == [False, True, True, True]
    assert math.isnan(store.areas[0]) and store.areas[1] > 2e10 and store.areas[3] > 0
    assert store.bounds[1].tolist()[::2] == [-180, 180]
    # The shortest path between two places on the 45th parallel runs north of it.
    assert store.bounds[2][3] == pytest.approx(45.996, abs=0.001)


# ---------------------------------------------------------------------------
# Finding
# ---------------------------------------------------------------------------

def test_find_by_place(queries, opened):
    store = opened[0]
    assert numbers(find(queries, store, {"within": WEST_THREE})) == [0, 1, 2]
    # The fourth square starts at -121.94, so an area that ends inside it meets it and does not hold it.
    wider = json.loads(json.dumps(WEST_THREE).replace("-121.945", "-121.935"))
    assert numbers(find(queries, store, {"within": wider})) == [0, 1, 2]
    assert numbers(find(queries, store, json.dumps({"intersects": wider}))) == [0, 1, 2, 3]
    near = {"within_distance": {"geometry": {"type": "Point", "coordinates": [-122.01, 47.005]}, "meters": 800}}
    assert numbers(find(queries, store, near)) == [0]
    near["within_distance"]["meters"] = 700
    result = find(queries, store, near)
    assert numbers(result) == [] and result["match_count"] == 0 and "projection" in result


def test_find_by_property_and_layer(queries, opened):
    store = opened[0]
    assert numbers(find(queries, store, {"properties": {"priority": "High"}})) == [0, 1, 2, 12]
    assert numbers(find(queries, store, {"properties": {"acres": {"gte": 12}}})) == [8, 9]
    assert numbers(find(queries, store, {"properties": {"name": {"contains": "ridge"}}})) == [10]
    assert numbers(find(queries, store, {"properties": {"priority": {"in": ["High"]}, "number": {"gt": 0, "lt": 50}}})) == [1, 2]
    assert numbers(find(queries, store, {"layer": "wells"})) == numbers(find(queries, store, {"layer": "l2"})) == [11]
    # A number is never ordered against text.
    assert numbers(find(queries, store, {"properties": {"acres": {"gt": "1"}}})) == []


@pytest.mark.parametrize("value, message", [
    ("{", "must be a JSON object"), ([1], "must be a JSON object"), ({"near": 1}, "unknown part: near"),
    ({"within": WEST_THREE, "intersects": WEST_THREE}, "not several"), ({"layer": "rivers"}, "no layer named rivers. It has: parcels"),
    ({"properties": {"colour": "red"}}, "no property named colour. It has: acres"), ({"properties": {"acres": {"near": 1}}}, "near is not a comparison"),
    ({"properties": {"acres": {"in": []}}}, "list of 1 to 100"), ({"within": {"type": "Point", "coordinates": [0, 0]}}, "within needs a polygon"),
    ({"within_distance": {"geometry": {"type": "Point", "coordinates": [0, 0]}}}, "number of metres"),
])
def test_a_filter_that_cannot_be_read_says_why(queries, opened, value, message):
    with pytest.raises(spatial.GeospatialInputError, match=message):
        find(queries, opened[0], value)


def test_pages_cover_every_match_once(queries, opened):
    store, seen, offset = opened[0], [], 0
    while offset is not None:
        page = find(queries, store, {"layer": "parcels"}, limit=4, offset=offset)
        assert page["match_count"] == 11
        seen, offset = seen + numbers(page), page.get("next_offset")
    assert seen == [*range(10), 12]
    for bad in ({"limit": 501}, {"limit": -1}, {"offset": -1}, {"limit": "many"}):
        with pytest.raises(spatial.GeospatialInputError):
            find(queries, store, **bad)


def test_an_answer_carries_measures_and_coordinates_only_when_asked(queries, opened, tmp_path):
    first = find(queries, opened[0], {"layer": "parcels"}, limit=1)["features"][0]
    assert "geometry" not in first and first["area"]["unit"] == "m2" and first["bounding_box"][0] == -122
    assert find(queries, opened[0], {"layer": "parcels"}, limit=1, include_geometry=True)["features"][0]["geometry"] == square(-122, 47)
    line = {"type": "LineString", "coordinates": [[index / 10_000, 0] for index in range(1500)]}
    (tmp_path / "large").mkdir()
    store = open_store({"type": "FeatureCollection", "features": [feature(line, text="y" * 900), feature(line)]}, tmp_path / "large")[0]
    both = find(queries, store, include_geometry=True)["features"]
    assert len(both[0]["geometry"]["coordinates"]) == 1500 and both[1]["geometry_left_out"] == "1,500 vertices"
    assert len(both[0]["properties"]["text"]) == queries.MAX_VALUE_CHARACTERS + 3


def test_found_features_match_a_full_search(queries, tmp_path):
    """The extent search must not lose a feature that the exact test would find, anywhere on Earth."""
    picker = random.Random(2273)
    data = [feature({"type": "Point", "coordinates": [picker.uniform(-180, 180), picker.uniform(-90, 90)]}) for _ in range(4000)]
    store = open_store({"type": "FeatureCollection", "features": data}, tmp_path)[0]
    for centre in ([179.5, 10], [-122, 47], [0, 89], [20, -88.5]):
        near = {"within_distance": {"geometry": {"type": "Point", "coordinates": centre}, "meters": 900_000}}
        expected = [
            index for index, item in enumerate(data)
            if spatial.GEOD.inv(*centre, *item["geometry"]["coordinates"])[2] <= 900_000 * 0.9997
        ]
        found = numbers(find(queries, store, near, limit=500))
        assert set(expected) <= set(found), centre
        assert all(spatial.GEOD.inv(*centre, *data[index]["geometry"]["coordinates"])[2] <= 900_001 for index in found)


def test_a_shape_that_is_not_valid_is_tested_and_said_to_be(queries, tmp_path):
    bow_tie = {"type": "Polygon", "coordinates": [[[0, 0], [0.1, 0.1], [0.1, 0], [0, 0.1], [0, 0]]]}
    store = open_store({"type": "FeatureCollection", "features": [feature(bow_tie, kind="a")]}, tmp_path)[0]
    result = find(queries, store, {"intersects": square(-0.05, -0.05, 0.2)})
    assert numbers(result) == [0] and result["features"][0]["not_a_valid_shape"] is True
    assert "tested as repaired" in result["notes"][0]
    summary = queries.summarize_features(store, "", None, read_geometry)
    assert "total_area" not in summary and "not valid shapes" in summary["notes"][0]


# ---------------------------------------------------------------------------
# Counting and ranking
# ---------------------------------------------------------------------------

def test_a_file_is_summarized_without_reading_it(queries, opened):
    store, reads, _files = opened
    result = queries.summarize_features(store, "", None, read_geometry)
    assert result["feature_count"] == 13 and result["geometry_types"] == {"Polygon": 10, "LineString": 1, "Point": 1, "none": 1}
    assert result["total_area"]["value"] == pytest.approx(sum(
        spatial.measure_geometry(read_geometry(square(-122 + index * 0.02, 47), "g"))["area"]["value"] for index in range(10)
    ), abs=0.1)
    assert result["total_length"]["value"] == pytest.approx(spatial.GEOD.inv(-122, 47.05, -121.8, 47.05)[2], abs=0.01)
    assert [item["name"] for item in result["properties"]] == ["number", "priority", "acres", "name"]
    assert reads.ranges == []


def test_a_summary_by_property_and_place(queries, opened):
    store = opened[0]
    result = queries.summarize_features(store, "priority", {"layer": "parcels"}, read_geometry)
    assert [(group["value"], group["feature_count"]) for group in result["groups"]] == [("Low", 7), ("High", 4)]
    assert sum(group["total_area"]["value"] for group in result["groups"]) == pytest.approx(result["total_area"]["value"], abs=0.01)
    assert queries.summarize_features(store, "priority", None, read_geometry)["groups"][-1]["value"] == "(no value)"
    placed = queries.summarize_features(store, "", {"intersects": WEST_THREE}, read_geometry)
    assert placed["feature_count"] == 3 and any("whole features" in note for note in placed["notes"])
    with pytest.raises(spatial.GeospatialInputError, match="no property named owner"):
        queries.summarize_features(store, "owner", None, read_geometry)


def test_many_groups_are_ranked_and_the_rest_counted(queries, tmp_path, monkeypatch):
    monkeypatch.setattr(queries, "MAX_GROUPS", 3)
    data = [feature(square(index, 0), name=f"n{min(index, 6)}") for index in range(10)]
    result = queries.summarize_features(open_store({"type": "FeatureCollection", "features": data}, tmp_path)[0], "name", None, read_geometry)
    assert result["groups"][0] == {**result["groups"][0], "value": "n6", "feature_count": 4}
    assert len(result["groups"]) == 3 and result["other_groups"]["group_count"] == 4 and result["other_groups"]["feature_count"] == 4


def test_the_nearest_features_are_ranked_by_ground_distance(queries, opened, tmp_path):
    store = opened[0]
    point = read_geometry([-122.05, 47.005], "point")
    # The road starts north-east of the point, between the second and the third square.
    assert numbers(queries.nearest_features(store, point, None, read_geometry, limit=4)) == [0, 1, 10, 2]
    result = queries.nearest_features(store, point, {"layer": "parcels"}, read_geometry, limit=3)
    assert numbers(result) == [0, 1, 2]
    assert result["features"][0]["distance"]["value"] == pytest.approx(spatial.GEOD.inv(-122.05, 47.005, -122, 47.005)[2], abs=0.05)
    inside = queries.nearest_features(store, read_geometry([-121.995, 47.005], "point"), None, read_geometry, limit=1)
    assert numbers(inside) == [0] and inside["features"][0]["distance"]["value"] == 0
    # From the far side of the Earth there is still a nearest one, and a filter still holds.
    far = queries.nearest_features(store, read_geometry([20, -30], "point"), {"layer": "wells"}, read_geometry, limit=5)
    assert numbers(far) == [11]
    assert far["features"][0]["distance"]["value"] == pytest.approx(spatial.GEOD.inv(20, -30, -121.5, 47.5)[2], rel=1e-6)
    # A shape round the opposite point is far away, not under the point: it is left out and said to be.
    (tmp_path / "far").mkdir()
    across = open_store({"type": "FeatureCollection", "features": [feature(square(19.5, -30.5, 1)), feature(square(-150, 20))]}, tmp_path / "far")[0]
    result = queries.nearest_features(across, read_geometry([-160, 30], "point"), None, read_geometry, limit=2)
    assert numbers(result) == [1] and "too far round" in result["notes"][0]
    with pytest.raises(spatial.GeospatialInputError, match="not a place"):
        queries.nearest_features(store, point, {"within": WEST_THREE}, read_geometry, limit=1)


# ---------------------------------------------------------------------------
# Access
# ---------------------------------------------------------------------------

DOCUMENT = {
    "id": "doc-1", "file_name": "parcels.zip", "geo_source_format": "Shapefile", "blob_path": "user-1/parcels.zip",
    "archived_blob_path": None, "geo_features_blob_path": "f", "geo_features_index_path": "i",
}


def hold(queries, files, scope="personal", **changes):
    queries.held.context = {"scope": scope, "document": {**DOCUMENT, **changes}}
    queries.held.blobs = {"f": Path(files.features_path).read_bytes(), "i": Path(files.index_path).read_bytes()}


def test_access_is_checked_for_every_read(queries, opened):
    hold(queries, opened[2])
    for _ in range(2):
        store, name = queries.open_feature_store("doc-1", "user-1")
        assert name == "parcels.zip" and numbers(find(queries, store, {"layer": "roads"})) == [10]
    # The index was remembered. The person's access was not.
    assert queries.held.users == ["user-1", "user-1"]
    assert queries.held.checked == [("user-documents", "user-1/parcels.zip", "user-1")] * 2
    # A person reading a file is looked up again by content screening. Someone reading a map isn't: the record is given.
    assert queries.held.resolver is None
    given = {**DOCUMENT}
    queries.open_document_store(given, "user-2", resolver=lambda *_arguments: given)
    assert queries.held.resolver("container", "path", "user-2") is given and queries.held.users == ["user-1", "user-1"]
    queries.held.refuse = PermissionError("held")
    with pytest.raises(PermissionError):
        queries.open_feature_store("doc-1", "user-1")
    queries.held.context = None
    with pytest.raises(spatial.GeospatialInputError, match="available to you") as refused:
        queries.open_feature_store("doc-1", "user-2")
    assert refused.value.error_type == "not_found"


@pytest.mark.parametrize("scope, changes, message", [
    ("chat", {}, "Upload it to a workspace"),
    ("personal", {"geo_source_format": None, "file_name": "notes.docx"}, "notes.docx is not a map file"),
    ("personal", {"geo_source_format": "GeoTIFF", "file_name": "dem.tif"}, "dem.tif is a raster"),
    ("personal", {"document_kind": "artifact", "title": "Field survey", "geo_source_format": None}, "Field survey is something a conversation made"),
    ("personal", {"geo_crs_state": "needed", "geo_source_format": None}, "names no coordinate system"),
    ("group", {"geo_features_blob_path": None}, "Enhanced Citations"),
    ("public", {"geo_features_index_path": "missing"}, "missing. Upload the file again"),
])
def test_a_file_whose_features_were_not_kept_says_what_to_do(queries, opened, scope, changes, message):
    hold(queries, opened[2], scope, **changes)
    with pytest.raises(spatial.GeospatialInputError, match=message) as refused:
        queries.open_feature_store("doc-1", "user-1")
    assert refused.value.error_type == "features_unavailable"


def test_an_earlier_revision_is_checked_at_its_own_path(queries, opened):
    hold(queries, opened[2], is_current_version=False, archived_blob_path="user-1/family/doc-1/parcels.zip")
    queries.open_feature_store("doc-1", "user-1")
    assert queries.held.checked[0][1] == "user-1/family/doc-1/parcels.zip"


def test_a_feature_is_named_by_its_number(queries, opened):
    assert queries.referenced_geometry(opened[0], 0, "parcels.zip") == square(-122, 47)
    with pytest.raises(spatial.GeospatialInputError, match="has no geometry"):
        queries.referenced_geometry(opened[0], 12, "parcels.zip")
    with pytest.raises(spatial.GeospatialInputError, match="from 0 to 12"):
        queries.referenced_geometry(opened[0], 13, "parcels.zip")


# ---------------------------------------------------------------------------
# Upload and deletion
# ---------------------------------------------------------------------------

def _upload(document, *, screened=False, fail=False):
    blobs, updates, logged = {}, {}, []

    class Container:
        def get_blob_client(self, path):
            def upload(handle, **_options):
                if fail:
                    raise OSError("storage is down")
                blobs[path] = handle.read()
            return types.SimpleNamespace(upload_blob=upload)

        def delete_blob(self, path):
            blobs.pop(path)

    import logging
    import tempfile
    namespace = {
        **{name: getattr(stores, name) for name in ("FEATURES_FILE_NAME", "INDEX_FILE_NAME", "STORE_VERSION", "build_feature_store")},
        "tempfile": tempfile, "logging": logging, "log_event": lambda message, **extra: logged.append((message, extra)),
        "current_extraction": lambda _id: object() if screened else None,
        "_get_documents_container": lambda **_scope: types.SimpleNamespace(
            # A point read answers with the SDK's own response type.
            read_item=lambda item, partition_key: CosmosDict(dict(document), response_headers={}),
        ),
        "_get_blob_container_name": lambda **_scope: "user-documents",
        "_get_blob_service_client": lambda: None, "_ensure_blob_container_ready": lambda _client, _name: Container(),
    }
    keep = run_definitions("functions_documents.py", {"_store_map_features"}, namespace)["_store_map_features"]
    return types.SimpleNamespace(
        blobs=blobs, updates=updates, logged=logged,
        run=lambda data: keep(data, "doc-1", "user-1", lambda **fields: updates.update(fields)),
    )


def test_upload_keeps_the_features_and_drops_the_ones_they_replace():
    collection = {"type": "FeatureCollection", "features": FEATURES}
    upload = _upload({"geo_features_blob_path": "old-f", "geo_features_index_path": "old-i"})
    upload.blobs.update({"old-f": b"", "old-i": b""})
    upload.run(collection)
    paths = [upload.updates["geo_features_blob_path"], upload.updates["geo_features_index_path"]]
    assert sorted(upload.blobs) == sorted(paths) and all(path.startswith("user-1/geo-features/doc-1/") for path in paths)
    assert stores.FeatureStore(upload.blobs[paths[1]], None).feature_count == 13
    assert "-122" not in repr(upload.logged)


def test_a_failed_or_screened_store_does_not_fail_the_upload():
    failed = _upload({}, fail=True)
    failed.run({"type": "FeatureCollection", "features": FEATURES})
    assert "geo_features_blob_path" not in failed.updates and "could not be stored" in failed.logged[-1][0]
    screened = _upload({}, screened=True)
    screened.run({"type": "FeatureCollection", "features": FEATURES})
    assert screened.blobs == {} and screened.updates == {}


def test_the_features_are_kept_only_with_the_original_and_deleted_with_it():
    source = (APP / "functions_documents.py").read_text("utf-8")
    body = source[source.index("def process_geospatial("):]
    guarded = body[body.index("if enable_enhanced_citations:"):body.index('update_callback(status="Processing map file...")')]
    assert "upload_to_blob(**args)" in guarded and "_store_map_features(" in guarded
    targets = run_definitions("functions_documents.py", {"get_document_blob_delete_targets"}, {
        "get_document_blob_storage_info": lambda document, **_scope: ("user-documents", document["blob_path"]),
    })["get_document_blob_delete_targets"]
    assert targets(DOCUMENT) == [("user-documents", path) for path in ("user-1/parcels.zip", "f", "i")]


def test_a_large_file_is_searched_in_a_small_part_of_its_size(queries, tmp_path):
    """Fifty thousand parcels: a search near one place must hold neither the file nor its shapes."""
    data = [feature(square(-125 + (index % 250) * 0.02, 40 + (index // 250) * 0.02), number=index, text="z" * 200) for index in range(50_000)]
    store, reads, files = open_store({"type": "FeatureCollection", "features": data}, tmp_path)
    del data
    tracemalloc.start()
    result = find(queries, store, {"within_distance": {"geometry": {"type": "Point", "coordinates": [-123, 42]}, "meters": 5000}})
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert 10 < result["match_count"] < 60
    assert files.bytes > 15_000_000 and sum(length for _offset, length in reads.ranges) < files.bytes / 10
    assert peak < files.bytes


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
