# map_layers.py
"""
Synthetic imagery layers for browser tests of the layers drawer.
Version: 1.0.407
Implemented in: 1.0.407

Layers as SimpleChat answers with them, and tiles as its tile route does. Nothing here is a real scene.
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
    """The tile route: which tokens work, which have run out, and which layers the catalog can't draw."""

    def __init__(self):
        self.asked = []
        self.expired = set()
        self.broken = set()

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
        return 200, _tile(number, int(query["z"]), int(query["x"]), int(query["y"]))

    def tokens(self):
        return {query["token"] for query in self.asked}
