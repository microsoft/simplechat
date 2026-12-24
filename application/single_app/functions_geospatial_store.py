# functions_geospatial_store.py
"""A map file's features, written once at upload so that later reads never parse the whole file.

Two files are derived from an uploaded map file, both in WGS 84:

* ``features.ndjson`` holds one GeoJSON feature on each line, in the file's order.
* ``features.index.json.gz`` holds, for each feature, where its line is, its layer, extent, vertex count,
  geodesic area and length, and for the file its layers and properties.

A reader loads the index, picks features by extent, and fetches only their lines. This module builds the
two files and reads them through a function that returns a range of bytes. Where the files are kept, and
who may read them, is not decided here.
"""

import gzip
import hashlib
import io
import json
import math
import os
from collections import OrderedDict, namedtuple

import numpy as np
import shapely
from shapely.errors import ShapelyError
from shapely.geometry import shape

from functions_geospatial_operations import feature_measures


STORE_VERSION = 1
FEATURES_FILE_NAME = "features.ndjson"
INDEX_FILE_NAME = "features.index.json.gz"

MAX_LISTED_PROPERTIES = 200
MAX_DISTINCT_VALUES = 50
MAX_DISTINCT_CHARACTERS = 80
# An index of 100,000 features is a few megabytes. A larger one was not written by this module.
MAX_INDEX_BYTES = 64 * 1024 * 1024

# Lines this close are fetched together: one longer read costs less than two requests.
READ_GAP_BYTES = 1024 * 1024
READ_BLOCK_BYTES = 8 * 1024 * 1024
MAX_BATCH_FEATURES = 5_000

StoreFiles = namedtuple("StoreFiles", "features_path index_path digest feature_count bytes")


def _root_features(data):
    if data["type"] == "FeatureCollection":
        return data["features"]
    return [data] if data["type"] == "Feature" else [{"type": "Feature", "geometry": data, "properties": None}]


class _PropertySummary:
    """What values a property holds: enough to filter on it or to colour by it."""

    def __init__(self):
        self.kinds, self.count, self.values = set(), 0, OrderedDict()
        self.low = self.high = None

    def add(self, value):
        if value is None:
            return
        self.count += 1
        if isinstance(value, bool):
            self.kinds.add("boolean")
        elif isinstance(value, (int, float)):
            self.kinds.add("number")
            self.low = value if self.low is None else min(self.low, value)
            self.high = value if self.high is None else max(self.high, value)
        elif isinstance(value, str):
            self.kinds.add("text")
        else:
            self.kinds.add("list or object")
            self.values = None
        if self.values is not None:
            if isinstance(value, str) and len(value) > MAX_DISTINCT_CHARACTERS:
                self.values = None
                return
            # True and 1 are one dictionary key in Python and two values in a file.
            self.values.setdefault((type(value) is bool, value), value)
            if len(self.values) > MAX_DISTINCT_VALUES:
                self.values = None

    def describe(self, name):
        described = {"name": name, "kind": " or ".join(sorted(self.kinds)) or "empty", "value_count": self.count}
        if self.low is not None:
            described["minimum"], described["maximum"] = self.low, self.high
        if self.values:
            described["values"] = list(self.values.values())
        return described


def build_feature_store(data, directory):
    """Write the two files for a validated GeoJSON document into ``directory``."""
    features_path = os.path.join(directory, FEATURES_FILE_NAME)
    index_path = os.path.join(directory, INDEX_FILE_NAME)
    columns = {name: [] for name in ("offset", "length", "layer", "type", "vertices", "bounds", "area", "line", "valid")}
    layers, properties, unlisted = OrderedDict(), OrderedDict(), set()
    digest, offset = hashlib.sha256(), 0

    with open(features_path, "wb") as handle:
        for feature in _root_features(data):
            line = json.dumps(feature, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8") + b"\n"
            handle.write(line)
            digest.update(line)
            measures = feature_measures(feature.get("geometry"))
            name = str(feature.get("layer") or "")
            layer = layers.setdefault(name, {"key": f"l{len(layers)}", "name": name, "feature_count": 0, "bounds": None})
            layer["feature_count"] += 1
            if measures.bounds:
                layer["bounds"] = _joined(layer["bounds"], measures.bounds)
            for name, value in (feature.get("properties") or {}).items():
                if name not in properties:
                    if len(properties) >= MAX_LISTED_PROPERTIES:
                        unlisted.add(name)
                        continue
                    properties[name] = _PropertySummary()
                properties[name].add(value)
            for column, value in (
                ("offset", offset), ("length", len(line)), ("layer", int(layer["key"][1:])), ("type", measures.type),
                ("vertices", measures.vertices), ("bounds", measures.bounds), ("area", measures.area),
                ("line", measures.length), ("valid", measures.valid),
            ):
                columns[column].append(value)
            offset += len(line)

    index = {
        "version": STORE_VERSION,
        "feature_count": len(columns["offset"]),
        "bytes": offset,
        "layers": list(layers.values()),
        "properties": [summary.describe(name) for name, summary in properties.items()],
        "unlisted_property_count": len(unlisted),
        "columns": columns,
    }
    with open(index_path, "wb") as handle:
        handle.write(gzip.compress(json.dumps(index, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), mtime=0))
    return StoreFiles(features_path, index_path, digest.hexdigest(), index["feature_count"], offset)


def _joined(first, second):
    if first is None:
        return list(second)
    return [min(first[0], second[0]), min(first[1], second[1]), max(first[2], second[2]), max(first[3], second[3])]


class FeatureStore:
    """Reads a map file's features. ``read_range(offset, length)`` returns those bytes of the features file."""

    def __init__(self, index_bytes, read_range):
        index = _load_index(index_bytes)
        columns = index["columns"]
        self._read_range = read_range
        self.feature_count = index["feature_count"]
        self.layers = index["layers"]
        self.properties = index["properties"]
        self.unlisted_property_count = index.get("unlisted_property_count", 0)
        self.offsets = np.array(columns["offset"], dtype=np.int64)
        self.lengths = np.array(columns["length"], dtype=np.int64)
        self.layer_numbers = np.array(columns["layer"], dtype=np.int32)
        self.types = columns["type"]
        self.vertices = np.array(columns["vertices"], dtype=np.int64)
        self.areas = np.array([math.nan if value is None else value for value in columns["area"]], dtype=float)
        self.line_lengths = np.array([math.nan if value is None else value for value in columns["line"]], dtype=float)
        self.valid = np.array(columns["valid"], dtype=bool)
        self.bounds = np.array(
            [value or [math.nan] * 4 for value in columns["bounds"]], dtype=float,
        ).reshape(self.feature_count, 4)
        # Features with no geometry have no box and are never found by place.
        self._located = np.flatnonzero(~np.isnan(self.bounds[:, 0]))
        self._tree = shapely.STRtree(shapely.box(*self.bounds[self._located].T))

    def with_reader(self, read_range):
        """This index with another way to read the lines, so a cached index holds no client."""
        copy = object.__new__(FeatureStore)
        copy.__dict__.update(self.__dict__)
        copy._read_range = read_range
        return copy

    def layer_number(self, name):
        """The number of a layer from its name or key, or None."""
        for number, layer in enumerate(self.layers):
            if name in (layer["name"], layer["key"]):
                return number
        return None

    def located_numbers(self):
        """The numbers of the features that have a place."""
        return self._located

    def numbers_near(self, boxes):
        """The numbers of the features whose extent meets any of the boxes, in the file's order."""
        found = [self._tree.query(shapely.box(*box)) for box in boxes]
        return np.unique(self._located[np.concatenate(found)]) if found else np.array([], dtype=np.int64)

    def features(self, numbers):
        """Yield batches of ``(number, feature)`` for these features, in ascending order."""
        numbers = np.asarray(numbers, dtype=np.int64)
        start = 0
        while start < len(numbers):
            first = int(self.offsets[numbers[start]])
            end, stop = first, start
            while stop < len(numbers) and stop - start < MAX_BATCH_FEATURES:
                offset, length = int(self.offsets[numbers[stop]]), int(self.lengths[numbers[stop]])
                if stop > start and (offset - end > READ_GAP_BYTES or offset + length - first > READ_BLOCK_BYTES):
                    break
                end, stop = offset + length, stop + 1
            block = self._read_range(first, end - first)
            if len(block) != end - first:
                raise ValueError("The features file is shorter than its index says.")
            yield [
                (int(number), json.loads(block[self.offsets[number] - first:self.offsets[number] - first + self.lengths[number]]))
                for number in numbers[start:stop]
            ]
            start = stop


def _load_index(index_bytes):
    with gzip.GzipFile(fileobj=io.BytesIO(index_bytes)) as handle:
        text = handle.read(MAX_INDEX_BYTES + 1)
    if len(text) > MAX_INDEX_BYTES:
        raise ValueError("The features index is too large.")
    index = json.loads(text)
    if index.get("version") != STORE_VERSION:
        raise ValueError("The features index has another version.")
    return index


def feature_shape(feature):
    """A stored feature's geometry in two dimensions, or None."""
    geometry = feature.get("geometry")
    if not geometry:
        return None
    try:
        return shapely.force_2d(shape(geometry))
    except (ShapelyError, ValueError, TypeError):
        return None
