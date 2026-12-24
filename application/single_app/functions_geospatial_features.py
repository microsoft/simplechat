# functions_geospatial_features.py
"""Find, count and rank the features of an uploaded map file, without loading the file into a chat.

Every read starts with the person's access to the document, checked now and not remembered, and then uses
the feature files that upload wrote (``functions_geospatial_store``). Those exist only when Enhanced
Citations is on, because only then does SimpleChat keep files in Blob Storage. There is no other source:
a file without them gets an answer that says what to do.

A filter is one JSON object, the same for every function::

    {"layer": "parcels",
     "within": <geometry>, "intersects": <geometry>,
     "within_distance": {"geometry": <geometry>, "meters": 500},
     "properties": {"priority": {"in": ["High", "Medium"]}, "acres": {"gte": 10}}}

All its parts must hold. At most one of the three places is given.
"""

import json
import math
import threading
import time
from collections import Counter, OrderedDict, namedtuple

import numpy as np
from azure.core.exceptions import ResourceNotFoundError

from config import CLIENTS
from content_screening.access import assert_blob_available
from functions_coordinate_systems import CRS_NEEDED
from functions_document_locations import get_document_blob_storage_info
from functions_geospatial_operations import (
    GeospatialInputError,
    LocalPlane,
    area_quantity,
    length_quantity,
    parse_meters,
)
from functions_geospatial_store import FeatureStore, feature_shape
from functions_search_service import resolve_document_context
from functions_workspace_artifacts import is_artifact_document


DEFAULT_PAGE_FEATURES = 50
MAX_TESTED_VERTICES = 2_000_000
MAX_REFERENCED_VERTICES = 100_000
MAX_CALL_SECONDS = 30
MAX_GROUPS = 200
MAX_PROPERTIES_SHOWN = 40
MAX_VALUE_CHARACTERS = 500
# The coordinates one answer may carry. Past it a feature gives its extent and vertex count instead.
MAX_ANSWER_VERTICES = 2_000
MAX_FILTER_PROPERTIES = 10
MAX_FILTER_VALUES = 100

_CACHED_INDEXES = 4
_CACHED_FEATURES = 200_000
_READ_SLOTS = threading.BoundedSemaphore(2)
_READ_SLOT_SECONDS = 20

_PLACES = ("within", "intersects", "within_distance")
_COMPARISONS = {
    "eq": lambda value, wanted: value == wanted,
    "ne": lambda value, wanted: value != wanted,
    "lt": lambda value, wanted: value < wanted,
    "lte": lambda value, wanted: value <= wanted,
    "gt": lambda value, wanted: value > wanted,
    "gte": lambda value, wanted: value >= wanted,
}

FeatureFilter = namedtuple("FeatureFilter", "layer place geometry meters properties")


# ---------------------------------------------------------------------------
# Opening a file
# ---------------------------------------------------------------------------

class _IndexCache:
    """The last few indexes read. An index never changes: its path holds a digest of what it describes."""

    def __init__(self):
        self._lock, self._stores = threading.Lock(), OrderedDict()

    def get(self, key):
        with self._lock:
            store = self._stores.get(key)
            if store is not None:
                self._stores.move_to_end(key)
            return store

    def put(self, key, store):
        with self._lock:
            self._stores[key] = store
            self._stores.move_to_end(key)
            while len(self._stores) > 1 and (
                len(self._stores) > _CACHED_INDEXES
                or sum(item.feature_count for item in self._stores.values()) > _CACHED_FEATURES
            ):
                self._stores.popitem(last=False)


_INDEXES = _IndexCache()


def _unavailable(reason):
    return GeospatialInputError(reason, error_type="features_unavailable")


def open_feature_store(document_id, user_id, *, conversation_id=None):
    """The features of a document this person can read, as ``(store, file name)``."""
    return open_feature_context(document_id, user_id, conversation_id=conversation_id)[:2]


def open_feature_context(document_id, user_id, *, conversation_id=None):
    """The same, with the kind of workspace that holds the document: ``(store, file name, scope)``."""
    checked = str(document_id or "").strip()
    if not checked:
        raise GeospatialInputError("Give the document_id of an uploaded map file.")
    context = resolve_document_context(
        checked, user_id, conversation_id=conversation_id, include_content=False,
    )
    document = (context or {}).get("document")
    if not document:
        raise GeospatialInputError("No document with that id is available to you.", error_type="not_found")
    if context["scope"] not in ("personal", "group", "public"):
        raise _unavailable(
            "This file was attached to the chat and not kept, so its features can't be read. Upload it to a workspace."
        )
    return (*open_document_store(document, user_id), context["scope"])


def open_document_store(document, user_id, *, resolver=None):
    """The features of a document that was just read, as ``(store, file name)``.

    The caller has already checked that this person may see the features. ``resolver`` is given when that came
    from something other than access to the file, such as a map it is drawn on: content screening then judges
    this record and doesn't look for the person's own access to the file.
    """
    file_name = str(document.get("file_name") or "")
    if is_artifact_document(document):
        raise _unavailable(
            f"{document.get('title') or 'This'} is something a conversation made, such as a shared map, and not an uploaded "
            "map file, so it has no file to read."
        )
    if document.get("geo_crs_state") == CRS_NEEDED:
        raise _unavailable(
            f"{file_name} names no coordinate system, so where its features are is not known. Someone who manages the "
            "document must choose one in the workspace first."
        )
    if not document.get("geo_source_format"):
        raise _unavailable(f"{file_name or 'This document'} is not a map file.")
    if document["geo_source_format"] == "GeoTIFF":
        raise _unavailable(
            f"{file_name} is a raster: a grid of values, with no features to list or count. "
            "Its extent, resolution and bands are in the document's text."
        )
    features_path, index_path = document.get("geo_features_blob_path"), document.get("geo_features_index_path")
    if not features_path or not index_path:
        raise _unavailable(
            f"The features of {file_name} were not kept. They are kept only while Enhanced Citations is turned on, and "
            "only for files uploaded since this was added. With it on, upload the file again."
        )
    container, original_path = get_document_blob_storage_info(
        document, prefer_archived=document.get("is_current_version") is False,
    )
    assert_blob_available(container, original_path, user_id, document_resolver=resolver)

    client = CLIENTS.get("storage_account_office_docs_client")
    if client is None:
        raise _unavailable("File storage is not available just now.")
    blobs = client.get_container_client(container)

    def read_range(offset, length):
        return blobs.get_blob_client(features_path).download_blob(offset=offset, length=length).readall()

    key = (container, index_path)
    store = _INDEXES.get(key)
    if store is None:
        try:
            store = FeatureStore(blobs.get_blob_client(index_path).download_blob().readall(), None)
        except ResourceNotFoundError as exc:
            raise _unavailable(f"The stored features of {file_name} are missing. Upload the file again.") from exc
        _INDEXES.put(key, store)
    return store.with_reader(read_range), file_name


# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------

def _filter_object(value):
    if value in (None, "", {}):
        return {}
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError) as exc:
            raise GeospatialInputError("filter_json must be a JSON object.") from exc
    if not isinstance(value, dict):
        raise GeospatialInputError("filter_json must be a JSON object.")
    unknown = set(value) - {"layer", "properties", *_PLACES}
    if unknown:
        raise GeospatialInputError(
            f"filter_json has an unknown part: {sorted(unknown)[0]}. It can hold layer, properties, within, intersects "
            "and within_distance."
        )
    return value


def _property_rules(value, store):
    if value in (None, {}):
        return []
    if not isinstance(value, dict) or len(value) > MAX_FILTER_PROPERTIES:
        raise GeospatialInputError(f"properties must be an object of at most {MAX_FILTER_PROPERTIES} properties.")
    known = {item["name"] for item in store.properties}
    rules = []
    for name, tests in value.items():
        if name not in known and not store.unlisted_property_count:
            raise GeospatialInputError(
                f"The file has no property named {name}. It has: {', '.join(sorted(known)[:MAX_PROPERTIES_SHOWN]) or 'none'}."
            )
        if not isinstance(tests, dict):
            tests = {"eq": tests}
        for test, wanted in tests.items():
            if test == "in":
                if not isinstance(wanted, list) or not 1 <= len(wanted) <= MAX_FILTER_VALUES:
                    raise GeospatialInputError(f"in takes a list of 1 to {MAX_FILTER_VALUES} values.")
            elif test == "contains":
                if not isinstance(wanted, str) or not wanted:
                    raise GeospatialInputError("contains takes a piece of text.")
            elif test not in _COMPARISONS:
                raise GeospatialInputError(
                    f"{test} is not a comparison. Use eq, ne, lt, lte, gt, gte, in or contains."
                )
            elif isinstance(wanted, (list, dict)):
                raise GeospatialInputError(f"{test} takes one value.")
            rules.append((name, test, wanted))
    return rules


def read_filter(value, store, read_geometry):
    """A checked filter. ``read_geometry(value, name)`` reads a geometry argument."""
    given = _filter_object(value)
    places = [place for place in _PLACES if given.get(place) is not None]
    if len(places) > 1:
        raise GeospatialInputError("Give one of within, intersects and within_distance, not several.")
    layer = None
    if given.get("layer") not in (None, ""):
        layer = store.layer_number(str(given["layer"]))
        if layer is None:
            raise GeospatialInputError(
                f"The file has no layer named {given['layer']}. It has: {', '.join(item['name'] for item in store.layers[:50])}."
            )
    place, geometry, meters = (places or [None])[0], None, 0.0
    if place == "within_distance":
        part = given[place]
        if not isinstance(part, dict):
            raise GeospatialInputError("within_distance must hold a geometry and meters.")
        geometry, meters = read_geometry(part.get("geometry"), "within_distance.geometry"), parse_meters(part.get("meters"), "meters")
    elif place:
        geometry = read_geometry(given[place], place)
    if place == "within" and geometry.geom_type not in ("Polygon", "MultiPolygon"):
        raise GeospatialInputError("within needs a polygon.")
    return FeatureFilter(layer, place, geometry, meters, _property_rules(given.get("properties"), store))


def _passes(properties, rules):
    for name, test, wanted in rules:
        value = properties.get(name)
        if test == "in":
            if value not in wanted:
                return False
        elif test == "contains":
            if value is None or wanted.casefold() not in str(value).casefold():
                return False
        elif test in ("eq", "ne"):
            if not _COMPARISONS[test](value, wanted):
                return False
        else:
            # A number is never compared with text: the property holds no such order.
            both = isinstance(value, (int, float)) and isinstance(wanted, (int, float))
            if not both and not (isinstance(value, str) and isinstance(wanted, str)):
                return False
            if not _COMPARISONS[test](value, wanted):
                return False
    return True


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

class _Clock:
    def __init__(self):
        self._end = time.monotonic() + MAX_CALL_SECONDS

    def check(self):
        if time.monotonic() > self._end:
            raise GeospatialInputError(
                f"This took longer than {MAX_CALL_SECONDS} seconds. Use a smaller area, or one layer.", error_type="too_slow",
            )


class _Matcher:
    """Runs one filter over a file and keeps count of what could not be tested."""

    def __init__(self, store, wanted):
        self.store, self.wanted, self.repaired, self.out_of_reach = store, wanted, 0, 0
        self.plane = self.area = None
        numbers = np.arange(store.feature_count)
        if wanted.place:
            self.plane = LocalPlane([wanted.geometry], reach=wanted.meters)
            self.area = self.plane.search_area(wanted.geometry, wanted.meters)
            numbers = store.numbers_near(self.plane.search_boxes(self.area))
        if wanted.layer is not None:
            numbers = numbers[store.layer_numbers[numbers] == wanted.layer]
        self.numbers = numbers
        if wanted.place and int(store.vertices[numbers].sum()) > MAX_TESTED_VERTICES:
            raise GeospatialInputError(
                f"The features near that place have more than {MAX_TESTED_VERTICES:,} vertices. Use a smaller area or one layer.",
                error_type="too_large",
            )

    def batches(self, clock):
        """Yield lists of ``(number, feature)`` that pass."""
        for batch in self.store.features(self.numbers):
            clock.check()
            passed = [
                (number, feature) for number, feature in batch
                if _passes(feature.get("properties") or {}, self.wanted.properties)
            ]
            if self.wanted.place and passed:
                shapes = [feature_shape(feature) for _number, feature in passed]
                flat, repaired, far = self.plane.to_plane_many(shapes)
                self.repaired += repaired
                self.out_of_reach += far
                holds = self.plane.covered_by(flat, self.area) if self.wanted.place == "within" else self.plane.meeting(flat, self.area)
                passed = [item for item, held in zip(passed, holds) if held]
            yield passed

    def notes(self):
        return _test_notes(self.repaired, self.out_of_reach)


def _test_notes(repaired, out_of_reach):
    notes = []
    if repaired:
        notes.append(f"{repaired} feature(s) near that place are not valid shapes in the file and were tested as repaired.")
    if out_of_reach:
        notes.append(f"{out_of_reach} feature(s) reach too far round the Earth to test and were left out.")
    return notes


def _value(value):
    if isinstance(value, str) and len(value) > MAX_VALUE_CHARACTERS:
        return value[:MAX_VALUE_CHARACTERS] + "..."
    if isinstance(value, (list, dict)):
        text = json.dumps(value, ensure_ascii=False)
        return value if len(text) <= MAX_VALUE_CHARACTERS else text[:MAX_VALUE_CHARACTERS] + "..."
    return value


def _describe(store, number, feature, budget, include_geometry):
    """One feature for an answer. Returns it with the vertices left for the rest."""
    properties = feature.get("properties") or {}
    described = {
        "feature": number,
        "geometry_type": store.types[number],
        "properties": {name: _value(value) for name, value in list(properties.items())[:MAX_PROPERTIES_SHOWN]},
    }
    if len(properties) > MAX_PROPERTIES_SHOWN:
        described["properties_left_out"] = len(properties) - MAX_PROPERTIES_SHOWN
    if len(store.layers) > 1:
        described["layer"] = store.layers[store.layer_numbers[number]]["name"]
    if not math.isnan(store.bounds[number][0]):
        described["bounding_box"] = [round(float(value), 7) for value in store.bounds[number]]
    if not store.valid[number]:
        described["not_a_valid_shape"] = True
    elif store.areas[number] > 0:
        described["area"] = area_quantity(float(store.areas[number]))
    elif store.line_lengths[number] > 0:
        described["length"] = length_quantity(float(store.line_lengths[number]))
    vertices = int(store.vertices[number])
    if include_geometry:
        if vertices <= budget:
            described["geometry"] = feature.get("geometry")
            budget -= vertices
        else:
            described["geometry_left_out"] = f"{vertices:,} vertices"
    return described, budget


def _held_slot():
    if not _READ_SLOTS.acquire(timeout=_READ_SLOT_SECONDS):
        raise GeospatialInputError("Other map files are being read just now. Try again in a moment.", error_type="busy")
    return _READ_SLOTS


def _whole_number(value, name, low, high):
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise GeospatialInputError(f"{name} must be a whole number.") from exc
    if isinstance(value, bool) or not low <= number <= high:
        raise GeospatialInputError(f"{name} must be from {low} to {high}.")
    return number


def find_features(store, filter_value, read_geometry, *, limit, offset=0, include_geometry=False, most=500):
    """One page of the features that pass a filter, with how many pass in all."""
    limit = _whole_number(limit or min(DEFAULT_PAGE_FEATURES, most), "limit", 1, most)
    offset = _whole_number(offset or 0, "offset", 0, 10_000_000)
    wanted = read_filter(filter_value, store, read_geometry)
    slot = _held_slot()
    try:
        clock, matcher = _Clock(), _Matcher(store, wanted)
        matched, page, budget = 0, [], MAX_ANSWER_VERTICES
        for passed in matcher.batches(clock):
            for number, feature in passed:
                if offset <= matched < offset + limit:
                    described, budget = _describe(store, number, feature, budget, include_geometry)
                    page.append(described)
                matched += 1
    finally:
        slot.release()
    result = {"match_count": matched, "features": page, "file_feature_count": store.feature_count}
    if offset + len(page) < matched:
        result["next_offset"] = offset + len(page)
    if matcher.plane:
        result["projection"] = matcher.plane.describe()
    if matcher.notes():
        result["notes"] = matcher.notes()
    return result


def summarize_features(store, group_by, filter_value, read_geometry):
    """Counts and totals, for the file or the features that pass a filter, by the values of a property."""
    wanted = read_filter(filter_value, store, read_geometry)
    group_by = str(group_by or "").strip()
    if group_by and group_by not in {item["name"] for item in store.properties}:
        raise GeospatialInputError(
            f"The file has no property named {group_by}. It has: "
            f"{', '.join(item['name'] for item in store.properties[:MAX_PROPERTIES_SHOWN]) or 'none'}."
        )
    groups, notes, plane = {}, [], None
    if group_by or wanted.place or wanted.properties:
        slot = _held_slot()
        try:
            clock, matcher = _Clock(), _Matcher(store, wanted)
            for passed in matcher.batches(clock):
                for number, feature in passed:
                    value = (feature.get("properties") or {}).get(group_by) if group_by else None
                    groups.setdefault(_group_label(value), []).append(number)
        finally:
            slot.release()
        notes, plane = matcher.notes(), matcher.plane
    else:
        numbers = np.arange(store.feature_count)
        groups[""] = numbers if wanted.layer is None else numbers[store.layer_numbers == wanted.layer]

    everything = np.concatenate([np.asarray(numbers, dtype=np.int64) for numbers in groups.values()]) if groups else np.array([], dtype=np.int64)
    result = {**_totals(store, everything), "file_feature_count": store.feature_count}
    if group_by:
        ranked = sorted(groups.items(), key=lambda item: (-len(item[1]), item[0]))
        result["group_by"] = group_by
        result["groups"] = [
            {"value": label, **_totals(store, np.asarray(numbers))} for label, numbers in ranked[:MAX_GROUPS]
        ]
        rest = [number for _label, numbers in ranked[MAX_GROUPS:] for number in numbers]
        if rest:
            result["other_groups"] = {"group_count": len(ranked) - MAX_GROUPS, **_totals(store, np.asarray(rest))}
    else:
        result["layers"] = store.layers[:50]
        result["properties"] = store.properties[:MAX_PROPERTIES_SHOWN]
        left_out = len(store.properties) - MAX_PROPERTIES_SHOWN + store.unlisted_property_count
        if left_out > 0:
            result["properties_left_out"] = left_out
    if wanted.place:
        notes.append("Areas and lengths are of whole features, including any part outside the place asked about.")
    if everything.size and not store.valid[everything].all():
        notes.append(f"{int((~store.valid[everything]).sum())} feature(s) are not valid shapes and are not in the totals of area and length.")
    if plane:
        result["projection"] = plane.describe()
    if notes:
        result["notes"] = notes
    return result


def _group_label(value):
    if value is None:
        return "(no value)"
    if isinstance(value, bool):
        return "true" if value else "false"
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text[:MAX_VALUE_CHARACTERS]


def _totals(store, numbers):
    totals = {
        "feature_count": int(len(numbers)),
        "geometry_types": dict(Counter(store.types[number] for number in numbers)),
    }
    area, length = float(np.nansum(store.areas[numbers])), float(np.nansum(store.line_lengths[numbers]))
    if area > 0:
        totals["total_area"] = area_quantity(area)
    if length > 0:
        totals["total_length"] = length_quantity(length)
    return totals


def nearest_features(store, point, filter_value, read_geometry, *, limit, include_geometry=False, most=500):
    """The features closest to a point, nearest first, each with its distance."""
    if point.geom_type != "Point":
        raise GeospatialInputError("point_json must be one position. For another shape use find_features with within_distance.")
    limit = _whole_number(limit or 5, "limit", 1, most)
    wanted = read_filter(filter_value, store, read_geometry)
    if wanted.place:
        raise GeospatialInputError("nearest_features takes layer and properties in filter_json, not a place.")
    plane, clock = LocalPlane([point]), _Clock()
    distances, tested, repaired, far = {}, set(), 0, 0
    slot = _held_slot()
    try:
        # The circle grows until it holds enough features. A feature inside it is nearer than any outside.
        radius = 1_000.0
        while True:
            everywhere = radius > 1_000_000
            if everywhere:
                numbers = store.located_numbers()
            else:
                numbers = store.numbers_near(plane.search_boxes(plane.search_area(point, radius)))
            if wanted.layer is not None:
                numbers = numbers[store.layer_numbers[numbers] == wanted.layer]
            numbers = np.array([number for number in numbers if int(number) not in tested], dtype=np.int64)
            tested.update(int(number) for number in numbers)
            if int(store.vertices[list(tested)].sum() if tested else 0) > MAX_TESTED_VERTICES:
                raise GeospatialInputError(
                    f"The features near that point have more than {MAX_TESTED_VERTICES:,} vertices. Use one layer or a property filter.",
                    error_type="too_large",
                )
            for batch in store.features(numbers):
                clock.check()
                passed = [
                    (number, feature) for number, feature in batch if _passes(feature.get("properties") or {}, wanted.properties)
                ]
                flat, fixed, away = plane.to_plane_many(
                    [feature_shape(feature) for _number, feature in passed], for_ranking=True,
                )
                repaired, far = repaired + fixed, far + away
                for (number, _feature), meters in zip(passed, plane.distances_from_centre(flat)):
                    if math.isfinite(meters):
                        distances[number] = float(meters)
            ranked = sorted(distances, key=lambda number: (distances[number], number))
            if everywhere or (len(ranked) >= limit and distances[ranked[limit - 1]] <= radius):
                break
            radius *= 4
        # The features themselves were not held while searching, so the ones that won are read again.
        chosen = dict(item for batch in store.features(sorted(ranked[:limit])) for item in batch)
    finally:
        slot.release()
    nearest, budget = [], MAX_ANSWER_VERTICES
    for number in ranked[:limit]:
        described, budget = _describe(store, number, chosen[number], budget, include_geometry)
        nearest.append({"distance": length_quantity(distances[number]), **described})
    result = {"features": nearest, "file_feature_count": store.feature_count}
    notes = _test_notes(repaired, far)
    if notes:
        result["notes"] = notes
    return result


def referenced_geometry(store, number, file_name):
    """The geometry of one feature, for a calculation that names it by its number."""
    number = _whole_number(number, "feature", 0, max(store.feature_count - 1, 0))
    feature = next(iter(store.features([number])))[0][1]
    if not feature.get("geometry"):
        raise GeospatialInputError(f"Feature {number} of {file_name} has no geometry.")
    return feature["geometry"]
