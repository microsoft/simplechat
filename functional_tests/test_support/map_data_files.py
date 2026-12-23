# map_data_files.py
"""Synthetic uploaded map files, as the feature store upload writes, for the data layer tests."""

import sys
import tempfile
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[2] / "application" / "single_app"
sys.path.insert(0, str(APP_DIR))

from functions_geospatial_store import FeatureStore, build_feature_store  # noqa: E402


def square(west, south, size=0.01):
    return {"type": "Polygon", "coordinates": [[
        [west, south], [west + size, south], [west + size, south + size], [west, south + size], [west, south],
    ]]}


def feature(geometry, layer="parcels", **properties):
    return {"type": "Feature", "layer": layer, "geometry": geometry, "properties": properties}


def store_of(features):
    """An opened feature store for these features, kept in memory."""
    with tempfile.TemporaryDirectory() as directory:
        files = build_feature_store({"type": "FeatureCollection", "features": features}, directory)
        data, index = Path(files.features_path).read_bytes(), Path(files.index_path).read_bytes()
    return FeatureStore(index, lambda offset, length: data[offset:offset + length])


def parcels():
    """Four parcels going east from -122, a road, a well and a record with no place."""
    return [
        feature(square(-122 + index * 0.05, 47), number=index, priority=("High", "High", "Low", None)[index], acres=index * 2.5, notes="x" * 700)
        for index in range(4)
    ] + [
        feature({"type": "LineString", "coordinates": [[-122, 47.05], [-121.8, 47.05]]}, "roads", name="Ridge Road"),
        feature({"type": "Point", "coordinates": [-121.5, 47.5]}, "wells", name="Well 7"),
        feature(None, "parcels", number=99, priority="High"),
        feature(None, "plans", name="No place"),
    ]


def parcels_store():
    return store_of(parcels())
