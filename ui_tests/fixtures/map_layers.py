# map_layers.py
"""
Synthetic imagery and data layers for browser tests of the Layers tab.
Version: 1.0.468
Implemented in: 1.0.464

Layers as SimpleChat answers with them, and tiles and features as its two routes do. Nothing here is a real
scene or a real place.
"""

import io
import math
from urllib.parse import parse_qs, urlsplit

from PIL import Image

BOUNDS = [-122.42, 47.56, -122.27, 47.66]
RAMP = {
    "type": "ramp", "min": -0.2, "max": 0.8, "unit": "NDVI",
    "stops": [{"value": -0.2, "color": "#a50026"}, {"value": 0.3, "color": "#ffffbf"}, {"value": 0.8, "color": "#006837"}],
}
ELEVATION = {
    "type": "ramp", "min": 12.5, "max": 4392, "unit": "",
    "stops": [{"value": 12.5, "color": "#1a6b3c"}, {"value": 4392, "color": "#ffffff"}],
}
CLASSES = {
    "type": "classes",
    "classes": [
        {"value": 1, "name": "Water", "color": "#419bdf"}, {"value": 2, "name": "Trees", "color": "#397d49"},
        {"value": 7, "name": "Built area", "color": "#c4281b"},
    ],
}


def layer(number, title, *, token="first", legend=None, items=None, **fields):
    source = {
        "type": "planetary_computer", "action_id": "act-1", "action_scope": "global", "collection": "sentinel-2-l2a",
        "render": "natural_colour", **({"items": items} if items else {"item": f"SCENE_{number}"}),
    }
    dates = {"acquired_at": "2026-08-24T18:59:11Z"} if not items else {
        "acquired_from": "2026-08-20T00:00:00Z", "acquired_to": "2026-08-24T18:59:11Z",
    }
    return {
        "id": f"L-{number:04d}", "kind": "raster", "title": title, "source": source, **dates, "bounds": BOUNDS,
        "min_zoom": 6, "max_zoom": 14, "opacity": 1, "visible": True, "order": number, "legend": legend,
        "attribution": "Synthetic Sentinel data", "status": "active", "created_version": 2, "updated_version": 2,
        "tile_token": tile_token(number, token), **fields,
    }


def data_layer(number, title, *, token="first", color_by=None, label_property=None, **fields):
    return {
        "id": f"L-{number:04d}", "kind": "vector", "title": title, "bounds": BOUNDS, "opacity": 1, "visible": True, "order": number,
        "source": {"type": "uploaded_vector", "document_id": f"doc-{number}", "document_scope": "group", "layer_key": "l0"},
        "feature_count": 48, "vertex_count": 240, "label_property": label_property,
        "style": {
            "color": ("#0072b2", "#185fa5", "#7a3e9d")[number % 3], "fill_opacity": 0.45, "line_width": 2, "color_by": color_by,
        },
        "status": "active", "created_version": 2, "updated_version": 2, "tile_token": tile_token(number, token), **fields,
    }


def uploaded_raster(number, title, *, token="first", legend=ELEVATION, **fields):
    """A GeoTIFF from a workspace, which has no scene and may have no date."""
    made = layer(number, title, token=token, legend=legend, attribution="Uploaded file", **fields)
    made["source"] = {
        "type": "uploaded_raster", "document_id": f"doc-{number}", "document_scope": "group", "render": "terrain", "bands": [1],
    }
    made.pop("acquired_at")
    return made


def tile_token(number, name):
    return f"synthetic-tile-token-{number}-{name}"


def _tile(number, z, x, y):
    """A smooth pattern that runs on from tile to tile, in a color of its own for each layer."""
    tint = ((60, 120, 70), (150, 110, 50), (60, 90, 150))[number % 3]
    image = Image.new("RGB", (64, 64))
    scale = 2 ** (z - 11)
    image.putdata([
        tuple(max(0, min(255, int(value + 45 * math.sin((x + i / 64) / scale * 9) * math.cos((y + j / 64) / scale * 7)))) for value in tint)
        for j in range(64) for i in range(64)
    ])
    output = io.BytesIO()
    image.resize((256, 256)).save(output, "WEBP", quality=80)
    return output.getvalue()


class TileRoute:
    """The tile route: which tokens work, which have run out, which layers can't be drawn, and which files are closed."""

    def __init__(self):
        self.asked = []
        self.expired = set()
        self.broken = set()
        self.closed = set()

    def answer(self, url):
        parts = urlsplit(url)
        if parts.path != "/api/map-layers/tile":
            return None
        query = {name: values[0] for name, values in parse_qs(parts.query).items()}
        self.asked.append(query)
        number = int(query["token"].split("-")[3])
        if query["token"] in self.expired:
            return 401, {"error": "This imagery link has expired. Reload the map to continue.", "error_code": "token_expired"}
        if number in self.broken:
            return 502, {"error": "The imagery catalog couldn't draw this tile.", "error_code": "catalog_failed"}
        if number in self.closed:
            return 404, {"error": "This file isn't available to you.", "error_code": "layer_unavailable"}
        return 200, _tile(number, int(query["z"]), int(query["x"]), int(query["y"]))

    def tokens(self):
        return {query["token"] for query in self.asked}


def _parcels():
    """Eight by six lots over the whole box, with a priority and a score that change from west to east."""
    west, south, east, north = BOUNDS
    wide, high = (east - west) / 8, (north - south) / 6
    for number in range(48):
        column, row = number % 8, number // 8
        left, bottom = west + column * wide, south + row * high
        right, top = left + wide * 0.86, bottom + high * 0.86
        yield {
            "type": "Feature", "id": number,
            "geometry": {"type": "Polygon", "coordinates": [[[left, bottom], [right, bottom], [right, top], [left, top], [left, bottom]]]},
            "properties": {
                "parcel": f"Lot {number + 1}", "priority": ("High", "Medium", "Low", None)[(column // 2 + row) % 4],
                "Risk score": None if number == 20 else round((column * 9 + row * 7) * 1.02, 1), "acres": 2.5 + number / 4,
            },
        }


def _trails():
    west, south, east, north = BOUNDS
    for number in range(3):
        yield {
            "type": "Feature", "id": number, "properties": {"name": f"Trail {number + 1}"},
            "geometry": {"type": "LineString", "coordinates": [
                [west + (east - west) * step / 40, south + (north - south) * (0.25 + number * 0.25 + 0.08 * math.sin(step / 4 + number))]
                for step in range(41)
            ]},
        }


class FeatureRoute:
    """The features route: which tokens work, which files are gone, and how much one answer may hold."""

    def __init__(self):
        self.asked = []
        self.expired = set()
        self.gone = set()
        self.whole = True
        self.most = 1000
        self.one_shape = False

    def answer(self, url):
        parts = urlsplit(url)
        if parts.path != "/api/map-layers/features":
            return None
        query = {name: values[0] for name, values in parse_qs(parts.query).items()}
        self.asked.append(query)
        if query["token"] in self.expired:
            return 401, {"error": "This map layer's link has expired. Reload the map to continue.", "error_code": "token_expired"}
        if int(query["token"].split("-")[3]) in self.gone:
            return 404, {"error": "The file behind this layer is no longer available.", "error_code": "layer_unavailable"}
        features = list(_trails() if query["token"].split("-")[3] == "4" else _parcels())
        if self.one_shape:
            west, south, east, north = BOUNDS
            features = [{
                "type": "Feature", "id": 0,
                "geometry": {"type": "Polygon", "coordinates": [[[west, south], [east, south], [east, north], [west, north], [west, south]]]},
                "properties": {"parcel": "Lot <b>1</b>", "priority": "High", "note": "<img src=x onerror=alert(1)>"},
            }]
        if len(features) > self.most:
            return 200, {"type": "FeatureCollection", "complete": False, "features": [], "reason": "too_many"}
        return 200, {"type": "FeatureCollection", "complete": self.whole, "features": features}

    def tokens(self):
        return {query["token"] for query in self.asked}
