# functions_planetary_computer.py
"""The Planetary Computer action's catalogs, requests and render presets.

An action reads one of two catalogs, both of which speak STAC:

* ``public_catalog``: Microsoft's public Planetary Computer data catalog. No sign-in.
* ``geocatalog``: an organization's own Planetary Computer Pro GeoCatalog, read with SimpleChat's
  managed identity.

Every request goes to the chosen catalog's own host, on a path built here from a checked id. An
address found in a catalog's reply (an asset ``href``, a ``next`` link, a TileJSON) is never requested
and never returned, so a catalog record cannot steer the server to another address. A reply is copied
field by field into what the action returns.

The area a person searches can be sensitive. It is never written to a log here: a log record names the
collection, the result count, the duration and the outcome.

What an action may be configured to do is in ``planetary_computer_settings``.
"""

import json
import logging
import math
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Collection, Dict, List, Optional, Tuple, Union
from urllib.parse import quote, unquote

import requests
from azure.core.exceptions import AzureError
from azure.identity import DefaultAzureCredential

from functions_appinsights import log_event
from functions_outbound_destinations import OutboundDestinationError
from functions_outbound_http import create_guarded_session
from planetary_computer_settings import (
    CATALOG_SOURCE_GEOCATALOG,
    CATALOG_SOURCE_PUBLIC,
    GEOCATALOG_TOKEN_SCOPES,
    ID_PATTERN,
    PUBLIC_CATALOG_ENDPOINT,
    get_catalog_source,
    normalize_geocatalog_endpoint,
)


PLANETARY_COMPUTER_SCENES_RENDER_TYPE = "imagery_search_results"

PUBLIC_STAC_PATH = "/api/stac/v1"
PUBLIC_DATA_PATH = "/api/data/v1"
GEOCATALOG_STAC_PATH = "/stac"
GEOCATALOG_DATA_PATH = "/data"
GEOCATALOG_API_VERSION = "2026-04-15"

DEFAULT_SCENES = 10
MAX_COLLECTIONS_LISTED = 25
MAX_AREA_POSITIONS = 500
MAX_AREA_CHARACTERS = 32768
MAX_FILTERS = 10
MAX_FILTER_VALUES = 20
MAX_SCENE_PROPERTIES = 60
MAX_ASSETS = 60
MAX_BANDS_PER_ASSET = 20
MAX_TITLE_CHARACTERS = 200
MAX_DESCRIPTION_CHARACTERS = 600
MAX_PROPERTY_CHARACTERS = 200

CONNECT_TIMEOUT_SECONDS = 5
READ_TIMEOUT_SECONDS = 20
REQUEST_DEADLINE_SECONDS = 45
TOKEN_REFRESH_MARGIN_SECONDS = 300
CATALOG_CACHE_SECONDS = 900
CATALOG_CACHE_ENTRIES = 200

COLLECTIONS_MAX_BYTES = 4 * 1024 * 1024
SEARCH_MAX_BYTES = 2 * 1024 * 1024
ITEM_MAX_BYTES = 1024 * 1024
RENDER_OPTIONS_MAX_BYTES = 256 * 1024
TILE_MAX_BYTES = 2 * 1024 * 1024

# What a published view may ask of the tiler. A view that asks for anything else is not drawn, because
# leaving the parameter out would draw a different picture. The last two only choose the file's form.
TILER_PARAMETERS = frozenset({
    "assets", "asset_bidx", "asset_as_band", "expression", "rescale", "color_formula", "colormap", "colormap_name",
    "nodata", "resampling", "unscale",
})
IGNORED_TILER_PARAMETERS = frozenset({"format", "tile_format"})
MAX_TILER_PARAMETERS = 40
# The tiler's answers for a tile with no picture: outside the scene, or a scene the catalog no longer has.
NO_TILE_STATUSES = frozenset({404, 424})

PROPERTY_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9_:.-]{0,79}")
DATE_ONLY_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}")
URL_PATTERN = re.compile(r"(?i)\b(?:https?|s3|gs|abfss?|wasbs?)://\S+")

FILTER_OPERATORS = ("eq", "lt", "lte", "gt", "gte", "in")
SORT_ORDERS = {
    "newest": [{"field": "properties.datetime", "direction": "desc"}],
    "oldest": [{"field": "properties.datetime", "direction": "asc"}],
    "least_cloud": [{"field": "properties.eo:cloud_cover", "direction": "asc"}],
}


class CatalogError(Exception):
    """A catalog call that did not return data. ``message`` is safe to show to people and the model."""

    def __init__(self, message: str, error_type: str, status: Optional[int] = None):
        super().__init__(message)
        self.message = message
        self.error_type = error_type
        self.status = status


# --- Render presets -----------------------------------------------------------------------------
#
# A preset names one way of drawing a collection: the tiler parameters it uses, and the legend that
# explains the picture. The model chooses a preset by name and never writes a band expression, a
# colour map or a filter. The parameters stay on the server: an answer carries the name, the meaning
# and the legend. Adding a preset is a change here with its test.
#
# The colour stops of ``rdylgn`` and the land cover colours were read from the catalog's own legend
# endpoints, and the class names from the collection's asset metadata, on 2026-12-21. The normalized
# burn ratio is not a view the catalog publishes; one tile was rendered per collection to check it.

_INDEX_LEGEND = {
    "type": "ramp",
    "min": -1,
    "max": 1,
    "unit": "index",
    "stops": [
        {"value": -1, "color": "#a40126"},
        {"value": -0.5, "color": "#f78a51"},
        {"value": 0, "color": "#fdfdbc"},
        {"value": 0.5, "color": "#85ca66"},
        {"value": 1, "color": "#016937"},
    ],
}

_LAND_COVER_LEGEND = {
    "type": "classes",
    "classes": [
        {"value": 1, "name": "Water", "color": "#419bdf"},
        {"value": 2, "name": "Trees", "color": "#397d49"},
        {"value": 4, "name": "Flooded vegetation", "color": "#7a87c6"},
        {"value": 5, "name": "Crops", "color": "#e49635"},
        {"value": 7, "name": "Built area", "color": "#c4281b"},
        {"value": 8, "name": "Bare ground", "color": "#a59b8f"},
        {"value": 9, "name": "Snow/ice", "color": "#a8ebff"},
        {"value": 10, "name": "Clouds", "color": "#616161"},
        {"value": 11, "name": "Rangeland", "color": "#e3e2c3"},
    ],
}


def _index_parameters(expression: str) -> Dict[str, Any]:
    return {
        "expression": expression,
        "asset_as_band": "true",
        "rescale": "-1,1",
        "colormap_name": "rdylgn",
        "nodata": "0",
    }


_NATURAL_COLOUR = "True colour, as the eye would see it."
_NDVI = "Vegetation index (NDVI): higher is denser, healthier vegetation."
_NBR = "Burn index (NBR): low values are burned or bare ground, high values are healthy vegetation."

RENDER_PRESETS: Dict[str, Dict[str, Dict[str, Any]]] = {
    "sentinel-2-l2a": {
        "natural_colour": {
            "meaning": _NATURAL_COLOUR,
            "parameters": {
                "assets": ["B04", "B03", "B02"],
                "nodata": "0",
                "color_formula": "Gamma RGB 3.2 Saturation 0.8 Sigmoidal RGB 25 0.35",
            },
            "legend": None,
        },
        "shortwave_infrared": {
            "meaning": "False colour from shortwave infrared: shows burn scars and ground hidden by smoke.",
            "parameters": {
                "assets": ["B12", "B8A", "B04"],
                "nodata": "0",
                "color_formula": "Gamma RGB 3.7 Saturation 1.5 Sigmoidal RGB 15 0.35",
            },
            "legend": None,
        },
        "ndvi": {
            "meaning": _NDVI,
            "parameters": _index_parameters("(B08-B04)/(B08+B04)"),
            "legend": _INDEX_LEGEND,
        },
        "nbr": {
            "meaning": _NBR,
            "parameters": _index_parameters("(B8A-B12)/(B8A+B12)"),
            "legend": _INDEX_LEGEND,
        },
    },
    "landsat-c2-l2": {
        "natural_colour": {
            "meaning": _NATURAL_COLOUR,
            "parameters": {
                "assets": ["red", "green", "blue"],
                "nodata": "0",
                "color_formula": "gamma RGB 2.7, saturation 1.5, sigmoidal RGB 15 0.55",
            },
            "legend": None,
        },
        "ndvi": {
            "meaning": _NDVI,
            "parameters": _index_parameters("(nir08-red)/(nir08+red)"),
            "legend": _INDEX_LEGEND,
        },
        "nbr": {
            "meaning": _NBR,
            "parameters": _index_parameters("(nir08-swir22)/(nir08+swir22)"),
            "legend": _INDEX_LEGEND,
        },
    },
    "io-lulc-annual-v02": {
        "land_cover_classes": {
            "meaning": "Land use and land cover for one year, one colour per class.",
            "parameters": {"assets": ["data"], "colormap_name": "io-lulc-9-class"},
            "legend": _LAND_COVER_LEGEND,
        },
    },
}
DEFAULT_PRESET = "default"


# --- What a caller asked for --------------------------------------------------------------------

def require_id(value: Any, label: str) -> str:
    text = str(value or "").strip()
    if ID_PATTERN.fullmatch(text) is None:
        raise ValueError(f"{label} is not a valid id. Use an id returned by this action.")
    return text


def _position(value: Any) -> None:
    if (
        not isinstance(value, (list, tuple)) or len(value) not in (2, 3)
        or any(isinstance(part, bool) or not isinstance(part, (int, float)) or not math.isfinite(part) for part in value)
        or not -180 <= value[0] <= 180 or not -90 <= value[1] <= 90
    ):
        raise ValueError("Area positions must be [longitude, latitude] in WGS 84 degrees.")


def _ring(value: Any) -> int:
    if not isinstance(value, (list, tuple)) or len(value) < 4:
        raise ValueError("Each polygon ring needs at least four positions.")
    for position in value:
        _position(position)
    if list(value[0]) != list(value[-1]):
        raise ValueError("Each polygon ring must end at the position it starts from.")
    return len(value)


def _polygon(value: Any) -> int:
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError("A polygon needs at least one ring.")
    return sum(_ring(ring) for ring in value)


def parse_area(area_json: Any) -> Dict[str, Any]:
    """The STAC search part for an area: ``bbox`` or ``intersects``."""
    area = area_json
    if isinstance(area_json, str):
        if len(area_json) > MAX_AREA_CHARACTERS:
            raise ValueError("area_json is too large. Simplify the area or use its bounding box.")
        try:
            area = json.loads(area_json)
        except ValueError as exc:
            raise ValueError("area_json must be JSON: a [west, south, east, north] box or a GeoJSON geometry.") from exc
    if isinstance(area, (list, tuple)):
        if len(area) != 4:
            raise ValueError("A bounding box is [west, south, east, north].")
        _position(area[:2])
        _position(area[2:])
        west, south, east, north = area
        if west >= east or south >= north:
            raise ValueError(
                "A bounding box is [west, south, east, north], with west less than east and south less than "
                "north. Search each side separately for an area that crosses the 180 degree line."
            )
        return {"bbox": [west, south, east, north]}
    if not isinstance(area, dict):
        raise ValueError("area_json must be a [west, south, east, north] box or a GeoJSON geometry.")
    kind, coordinates = area.get("type"), area.get("coordinates")
    if kind == "Point":
        _position(coordinates)
        count = 1
    elif kind == "Polygon":
        count = _polygon(coordinates)
    elif kind == "MultiPolygon" and isinstance(coordinates, (list, tuple)) and coordinates:
        count = sum(_polygon(polygon) for polygon in coordinates)
    else:
        raise ValueError("area_json must be a GeoJSON Point, Polygon or MultiPolygon geometry, or a bounding box.")
    if count > MAX_AREA_POSITIONS:
        raise ValueError(f"The area has more than {MAX_AREA_POSITIONS} positions. Simplify it or use its bounding box.")
    return {"intersects": {"type": kind, "coordinates": coordinates}}


def _instant(value: Any, label: str, *, end: bool) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        if DATE_ONLY_PATTERN.fullmatch(text):
            day = datetime.fromisoformat(text).replace(tzinfo=timezone.utc)
            return day + timedelta(days=1) - timedelta(seconds=1) if end else day
        moment = datetime.fromisoformat(text)
    except (ValueError, OverflowError) as exc:
        raise ValueError(f"{label} must be an ISO 8601 date or date and time.") from exc
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment.astimezone(timezone.utc)


def parse_period(start: Any, end: Any) -> Optional[str]:
    """The STAC ``datetime`` interval. A date with no time is the whole day in UTC."""
    first, last = _instant(start, "start", end=False), _instant(end, "end", end=True)
    if first is None and last is None:
        return None
    if first is not None and last is not None and first > last:
        raise ValueError("start must not be after end.")
    return "/".join(
        ".." if moment is None else moment.strftime("%Y-%m-%dT%H:%M:%SZ") for moment in (first, last)
    )


def parse_cloud_cover(value: Any) -> Optional[float]:
    if value is None or str(value).strip() == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("max_cloud_cover must be a percentage from 0 to 100.") from exc
    if isinstance(value, bool) or not 0 <= number <= 100:
        raise ValueError("max_cloud_cover must be a percentage from 0 to 100.")
    return number


def _filter_value(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and math.isfinite(value):
        return value
    if isinstance(value, str) and 0 < len(value) <= MAX_PROPERTY_CHARACTERS:
        return value
    raise ValueError("A filter value must be a number, true, false or a short text.")


def parse_filters(filters_json: Any) -> Dict[str, Dict[str, Any]]:
    """Property filters as the STAC ``query`` part: ``{property: {operator: value}}`` and nothing else."""
    if filters_json in (None, "", {}):
        return {}
    filters = filters_json
    if isinstance(filters_json, str):
        try:
            filters = json.loads(filters_json)
        except ValueError as exc:
            raise ValueError("filters_json must be a JSON object.") from exc
    if not isinstance(filters, dict):
        raise ValueError("filters_json must be a JSON object.")
    if len(filters) > MAX_FILTERS:
        raise ValueError(f"filters_json can hold at most {MAX_FILTERS} properties.")
    query = {}
    for name, tests in filters.items():
        if PROPERTY_PATTERN.fullmatch(str(name)) is None:
            raise ValueError("filters_json names a property that is not valid.")
        if not isinstance(tests, dict):
            tests = {"eq": tests}
        checked = {}
        for operator, value in tests.items():
            if operator not in FILTER_OPERATORS:
                raise ValueError(f"A filter operator must be one of {', '.join(FILTER_OPERATORS)}.")
            if operator == "in":
                if not isinstance(value, list) or not 0 < len(value) <= MAX_FILTER_VALUES:
                    raise ValueError(f"The in operator takes a list of up to {MAX_FILTER_VALUES} values.")
                checked[operator] = [_filter_value(item) for item in value]
            else:
                checked[operator] = _filter_value(value)
        if not checked:
            raise ValueError("Each filter needs an operator and a value.")
        query[str(name)] = checked
    return query


def parse_limit(value: Any, maximum: int) -> int:
    if value is None or str(value).strip() == "":
        return min(DEFAULT_SCENES, maximum)
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("limit must be a whole number.") from exc
    if isinstance(value, bool) or not number.is_integer() or number < 1:
        raise ValueError("limit must be a whole number of at least 1.")
    return int(min(number, maximum))


def build_search_body(
    collection_id: str, area_json: Any, start: Any, end: Any, max_cloud_cover: Any,
    filters_json: Any, limit: int, sort: Any,
) -> Dict[str, Any]:
    order = str(sort or "newest").strip().lower()
    if order not in SORT_ORDERS:
        raise ValueError(f"sort must be one of {', '.join(SORT_ORDERS)}.")
    body = {
        "collections": [collection_id],
        **parse_area(area_json),
        "limit": limit,
        "sortby": SORT_ORDERS[order],
        # Asset addresses and links are never needed for a scene list, so they are not asked for.
        "fields": {"exclude": ["assets", "links", "geometry"]},
    }
    period = parse_period(start, end)
    if period:
        body["datetime"] = period
    query = parse_filters(filters_json)
    cloud = parse_cloud_cover(max_cloud_cover)
    if cloud is not None:
        query["eo:cloud_cover"] = {**query.get("eo:cloud_cover", {}), "lte": cloud}
    if query:
        body["query"] = query
    return body


# --- What a catalog returned --------------------------------------------------------------------

def _text(value: Any, limit: int) -> str:
    """Catalog text as one plain line with no address in it."""
    if not isinstance(value, str):
        return ""
    text = " ".join(URL_PATTERN.sub("[link]", value).split())
    return text if len(text) <= limit else f"{text[:limit - 1].rstrip()}…"


def _number(value: Any) -> Optional[float]:
    valid = not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)
    return value if valid else None


def _dicts(value: Any) -> List[Dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _texts(value: Any, limit: int = 20, characters: int = 80) -> List[str]:
    items = value if isinstance(value, list) else []
    return [text for text in (_text(item, characters) for item in items[:limit]) if text]


def _bbox(value: Any) -> Optional[List[float]]:
    if not isinstance(value, list) or len(value) not in (4, 6):
        return None
    if any(_number(part) is None for part in value):
        return None
    return value if len(value) == 4 else [value[0], value[1], value[3], value[4]]


def _without_empty(record: Dict[str, Any]) -> Dict[str, Any]:
    return {key: value for key, value in record.items() if value not in (None, "", [], {})}


def _resolution(asset: Dict[str, Any]) -> Optional[float]:
    if _number(asset.get("gsd")) is not None:
        return asset["gsd"]
    for name in ("raster:bands", "bands"):
        for band in _dicts(asset.get(name)):
            for key in ("spatial_resolution", "raster:spatial_resolution", "gsd"):
                if _number(band.get(key)) is not None:
                    return band[key]
    return None


def _asset(key: str, asset: Dict[str, Any]) -> Dict[str, Any]:
    bands = []
    for band in (_dicts(asset.get("eo:bands")) or _dicts(asset.get("bands")))[:MAX_BANDS_PER_ASSET]:
        described = _without_empty({
            "name": _text(band.get("name"), 80),
            "common_name": _text(band.get("common_name") or band.get("eo:common_name"), 80),
            "description": _text(band.get("description"), MAX_TITLE_CHARACTERS),
        })
        if described:
            bands.append(described)
    return _without_empty({
        "asset": _text(key, 80),
        "title": _text(asset.get("title"), MAX_TITLE_CHARACTERS),
        "media_type": _text(asset.get("type"), 120),
        "roles": _texts(asset.get("roles")),
        "resolution_m": _resolution(asset),
        "bands": bands,
    })


def _assets(value: Any) -> List[Dict[str, Any]]:
    items = value.items() if isinstance(value, dict) else ()
    return [_asset(str(key), asset) for key, asset in items if isinstance(asset, dict)][:MAX_ASSETS]


def normalize_collection(collection: Dict[str, Any]) -> Dict[str, Any]:
    """What a collection list shows of one collection."""
    extent = collection.get("extent") if isinstance(collection.get("extent"), dict) else {}
    temporal = extent.get("temporal") if isinstance(extent.get("temporal"), dict) else {}
    spatial = extent.get("spatial") if isinstance(extent.get("spatial"), dict) else {}
    interval = temporal.get("interval")
    interval = interval[0] if isinstance(interval, list) and interval and isinstance(interval[0], list) else []
    boxes = spatial.get("bbox")
    record = _without_empty({
        "id": _text(collection.get("id"), 128),
        "title": _text(collection.get("title"), MAX_TITLE_CHARACTERS),
        "description": _text(
            collection.get("msft:short_description") or collection.get("description"), MAX_DESCRIPTION_CHARACTERS,
        ),
        "start": _text(interval[0], 40) if interval else "",
        "bbox": _bbox(boxes[0]) if isinstance(boxes, list) and boxes else None,
        "licence": _text(collection.get("license"), 80),
        "keywords": _texts(collection.get("keywords")),
    })
    # A collection with no end is still being added to.
    record["end"] = _text(interval[1], 40) or None if len(interval) > 1 else None
    return record


def normalize_collection_detail(collection: Dict[str, Any]) -> Dict[str, Any]:
    record = normalize_collection(collection)
    summaries = collection.get("summaries") if isinstance(collection.get("summaries"), dict) else {}
    record["providers"] = [
        name for name in (_text(item.get("name"), 120) for item in _dicts(collection.get("providers"))[:10]) if name
    ]
    record["resolutions_m"] = [
        value for value in (summaries.get("gsd") if isinstance(summaries.get("gsd"), list) else [])[:10]
        if _number(value) is not None
    ]
    record["assets"] = _assets(collection.get("item_assets"))
    names = {"datetime", *(str(name) for name in summaries)}
    if any(name.startswith("eo:") for name in names):
        names.add("eo:cloud_cover")
    record["filterable_fields"] = sorted(
        name for name in names
        if PROPERTY_PATTERN.fullmatch(name) and name not in ("eo:bands", "raster:bands", "bands")
    )[:MAX_SCENE_PROPERTIES]
    return record


def _acquired(properties: Dict[str, Any]) -> Dict[str, str]:
    moment = _text(properties.get("datetime"), 40)
    if moment:
        return {"acquired_at": moment}
    return _without_empty({
        "acquired_from": _text(properties.get("start_datetime"), 40),
        "acquired_to": _text(properties.get("end_datetime"), 40),
    })


def normalize_scene(item: Dict[str, Any], collection_id: str) -> Optional[Dict[str, Any]]:
    """One row of a scene list, or None for an item whose id this action could not ask for again."""
    item_id = item.get("id")
    if not isinstance(item_id, str) or ID_PATTERN.fullmatch(item_id) is None:
        return None
    properties = item.get("properties") if isinstance(item.get("properties"), dict) else {}
    return {
        "item_id": item_id,
        "collection_id": collection_id,
        **_acquired(properties),
        "cloud_cover": _number(properties.get("eo:cloud_cover")),
        "platform": _text(properties.get("platform"), 80) or None,
        "bbox": _bbox(item.get("bbox")),
    }


def _property(value: Any) -> Any:
    if isinstance(value, bool) or _number(value) is not None:
        return value
    if isinstance(value, str):
        return _text(value, MAX_PROPERTY_CHARACTERS)
    if isinstance(value, list) and len(value) <= 20 and all(isinstance(part, (str, int, float)) for part in value):
        return [_property(part) for part in value]
    return None


def _footprint(geometry: Any) -> Optional[Dict[str, Any]]:
    try:
        return parse_area(geometry)["intersects"] if isinstance(geometry, dict) else None
    except ValueError:
        return None


def normalize_scene_detail(item: Dict[str, Any], collection_id: str) -> Optional[Dict[str, Any]]:
    record = normalize_scene(item, collection_id)
    if record is None:
        return None
    properties = item.get("properties") if isinstance(item.get("properties"), dict) else {}
    kept = {}
    for name, value in properties.items():
        if PROPERTY_PATTERN.fullmatch(str(name)) is None or len(kept) >= MAX_SCENE_PROPERTIES:
            continue
        shown = _property(value)
        if shown not in (None, "", []):
            kept[str(name)] = shown
    record["properties"] = kept
    record["footprint"] = _footprint(item.get("geometry"))
    record["assets"] = _assets(item.get("assets"))
    return record


def _published_legend(legend: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(legend, dict) or legend.get("type") not in ("continuous", "classmap", "interval"):
        return None
    return _without_empty({"type": legend["type"], "labels": _texts(legend.get("labels"))})


def _published_options(value: Any) -> List[Dict[str, Any]]:
    """A collection's published raster views, with the tiler parameters left out."""
    options = []
    for option in _dicts(value):
        name = _text(option.get("name"), 64)
        if not name or option.get("type") not in (None, "raster-tile"):
            continue
        options.append({
            "id": _text(option.get("id"), 64) or name,
            "name": name,
            "description": _text(option.get("description"), MAX_TITLE_CHARACTERS),
            "legend": _published_legend(option.get("legend")),
        })
    return options


def parse_view_options(options: Any) -> List[Tuple[str, str]]:
    """A published view's options, such as ``assets=B04&expression=(B08-B04)/(B08+B04)``, as parameters.

    Catalogs publish band arithmetic unencoded, so ``+`` is a plus sign here and not a space.
    """
    if not isinstance(options, str) or not options.strip():
        raise CatalogError("This view of the collection can't be drawn on a map.", "unsupported_view")
    parameters = []
    for part in options.strip().lstrip("?").split("&"):
        name, separator, value = part.partition("=")
        name = unquote(name).strip()
        if not part or name in IGNORED_TILER_PARAMETERS:
            continue
        if not separator or name not in TILER_PARAMETERS or len(parameters) >= MAX_TILER_PARAMETERS:
            raise CatalogError("This view of the collection can't be drawn on a map.", "unsupported_view")
        parameters.append((name, unquote(value)))
    return parameters


def _preset_parameters(preset: Dict[str, Any]) -> List[Tuple[str, str]]:
    return [
        (name, item) for name, value in preset["parameters"].items()
        for item in (value if isinstance(value, list) else [value])
    ]


def list_presets(
    source: str, collection_id: str, published: List[Dict[str, Any]], allowed: List[str],
) -> List[Dict[str, Any]]:
    """The render presets a collection offers: name, meaning and legend, never the tiler parameters."""
    if source == CATALOG_SOURCE_GEOCATALOG:
        presets = [
            {"preset": option["id"], "meaning": option["description"] or option["name"], "legend": option["legend"]}
            for option in published
        ]
    else:
        presets = [
            {"preset": name, "meaning": preset["meaning"], "legend": preset["legend"]}
            for name, preset in RENDER_PRESETS.get(collection_id, {}).items()
        ]
        if published:
            presets.append({
                "preset": DEFAULT_PRESET,
                "meaning": f"The collection's own published view: {published[0]['name']}.",
                "legend": published[0]["legend"],
            })
    return [preset for preset in presets if not allowed or preset["preset"] in allowed]


# --- Requests -----------------------------------------------------------------------------------

class TokenSource:
    """SimpleChat's own tokens for a GeoCatalog, reused until shortly before they expire."""

    def __init__(self, credential: Optional[Any] = None):
        self._credential = credential
        self._lock = threading.Lock()
        self._tokens: Dict[str, Tuple[str, float]] = {}

    def token(self, scope: str) -> str:
        with self._lock:
            cached = self._tokens.get(scope)
            if cached and cached[1] - TOKEN_REFRESH_MARGIN_SECONDS > time.time():
                return cached[0]
            if self._credential is None:
                self._credential = DefaultAzureCredential()
            access_token = self._credential.get_token(scope)
            self._tokens[scope] = (access_token.token, float(access_token.expires_on))
            return access_token.token


class CatalogCache:
    """What a catalog says about its collections, kept for 15 minutes. Holds no scene and no area."""

    def __init__(self):
        self._lock = threading.Lock()
        self._entries: Dict[Tuple[str, ...], Tuple[float, Any]] = {}

    def get(self, key: Tuple[str, ...]) -> Any:
        with self._lock:
            entry = self._entries.get(key)
            return entry[1] if entry and entry[0] > time.monotonic() else None

    def put(self, key: Tuple[str, ...], value: Any) -> None:
        with self._lock:
            if len(self._entries) >= CATALOG_CACHE_ENTRIES:
                self._entries.pop(min(self._entries, key=lambda item: self._entries[item][0]))
            self._entries[key] = (time.monotonic() + CATALOG_CACHE_SECONDS, value)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


_DEFAULT_TOKENS = TokenSource()
_DEFAULT_CACHE = CatalogCache()


class CatalogClient:
    """Reads one action's catalog. Every failure is a ``CatalogError``."""

    def __init__(
        self, manifest: Dict[str, Any], *, tokens: Optional[TokenSource] = None,
        cache: Optional[CatalogCache] = None, session_factory: Any = create_guarded_session,
    ):
        self.source = get_catalog_source(manifest)
        self._tokens = tokens or _DEFAULT_TOKENS
        self._cache = cache if cache is not None else _DEFAULT_CACHE
        self._session_factory = session_factory
        self._scope = None
        if self.source == CATALOG_SOURCE_PUBLIC:
            self._origin = PUBLIC_CATALOG_ENDPOINT
            self._stac = PUBLIC_STAC_PATH
        else:
            try:
                self._origin = normalize_geocatalog_endpoint(manifest.get("endpoint"))
            except ValueError as exc:
                raise CatalogError(str(exc), "configuration") from exc
            self._stac = GEOCATALOG_STAC_PATH
            self._scope = next(
                scope for suffix, scope in GEOCATALOG_TOKEN_SCOPES.items() if self._origin.endswith(suffix)
            )

    def _headers(self) -> Dict[str, str]:
        headers = {"Accept": "application/json"}
        if self._scope:
            try:
                headers["Authorization"] = f"Bearer {self._tokens.token(self._scope)}"
            except (AzureError, ValueError) as exc:
                raise CatalogError(
                    "SimpleChat's managed identity could not sign in to the GeoCatalog.", "authentication",
                ) from exc
        return headers

    def _request(
        self, operation: str, method: str, path: str, max_bytes: int, *,
        params: Union[Dict[str, str], List[Tuple[str, str]], None] = None, body: Optional[Dict[str, Any]] = None,
        collection_id: str = "", picture: bool = False, empty_statuses: Collection[int] = (),
    ) -> Any:
        """One bounded request to this catalog's own host. ``path`` is built by this class only.

        The reply is read as JSON, or with ``picture`` as bytes. A status in ``empty_statuses`` is None.
        """
        query: Any = list(params) if isinstance(params, list) else dict(params or {})
        if self.source == CATALOG_SOURCE_GEOCATALOG:
            if isinstance(query, list):
                query.append(("api-version", GEOCATALOG_API_VERSION))
            else:
                query["api-version"] = GEOCATALOG_API_VERSION
        started = time.monotonic()
        status, outcome = None, "failed"
        try:
            headers = self._headers()
            if picture:
                headers["Accept"] = "image/webp"
            with self._session_factory() as session:
                response = session.request(
                    method, f"{self._origin}{path}", params=query, json=body, headers=headers,
                    timeout=(CONNECT_TIMEOUT_SECONDS, READ_TIMEOUT_SECONDS), stream=True, allow_redirects=False,
                )
                try:
                    status = response.status_code
                    if status in empty_statuses:
                        outcome = "returned"
                        return None
                    self._raise_for_status(status)
                    payload = (self._read_bytes if picture else self._read)(response, max_bytes, started)
                finally:
                    response.close()
            outcome = "returned"
            return payload
        except OutboundDestinationError as exc:
            raise CatalogError(exc.public_message, "destination_policy") from exc
        except requests.Timeout as exc:
            raise CatalogError("The catalog did not answer in time. Try a smaller area or a shorter period.", "timeout") from exc
        except requests.RequestException as exc:
            raise CatalogError("The catalog could not be reached.", "unreachable") from exc
        finally:
            # The collection and the outcome only: never the area, the filters or an address.
            log_event(
                "[PLANETARY_COMPUTER] Catalog request",
                extra={
                    "operation": operation, "status": outcome, "service": self.source,
                    "resource": collection_id, "http_status": status,
                    "duration_ms": round((time.monotonic() - started) * 1000, 1),
                },
                level=logging.INFO if outcome == "returned" else logging.WARNING,
            )

    def _raise_for_status(self, status: int) -> None:
        if status == 200:
            return
        if status in (401, 403):
            raise CatalogError(
                "The GeoCatalog refused SimpleChat's identity. Give it the GeoCatalog Reader role on that resource."
                if self._scope else "The catalog refused the request.",
                "authorization", status,
            )
        if status == 404:
            raise CatalogError("The catalog has nothing with that id.", "not_found", status)
        if status == 429:
            raise CatalogError("The catalog is limiting requests. Wait a minute and try again.", "rate_limited", status)
        if status in (400, 422):
            raise CatalogError("The catalog did not accept the search. Check the filters and the dates.", "rejected", status)
        raise CatalogError(f"The catalog answered with HTTP {status}.", "service", status)

    @staticmethod
    def _read_bytes(response: Any, max_bytes: int, started: float) -> bytes:
        chunks, size = [], 0
        for chunk in response.iter_content(chunk_size=65536):
            size += len(chunk)
            if size > max_bytes:
                raise CatalogError("The catalog's reply is too large to read. Ask for fewer results.", "too_large")
            if time.monotonic() - started > REQUEST_DEADLINE_SECONDS:
                raise CatalogError("The catalog took too long to answer.", "timeout")
            chunks.append(chunk)
        return b"".join(chunks)

    def _read(self, response: Any, max_bytes: int, started: float) -> Any:
        content = self._read_bytes(response, max_bytes, started)
        try:
            return json.loads(content)
        except ValueError as exc:
            raise CatalogError("The catalog's reply could not be read.", "invalid_reply") from exc

    def _collection_path(self, collection_id: str) -> str:
        return f"{self._stac}/collections/{quote(require_id(collection_id, 'collection_id'), safe='')}"

    def collections(self) -> List[Dict[str, Any]]:
        key = (self._origin, "collections")
        cached = self._cache.get(key)
        if cached is None:
            payload = self._request("collections", "GET", f"{self._stac}/collections", COLLECTIONS_MAX_BYTES)
            listed = _dicts(payload.get("collections")) if isinstance(payload, dict) else []
            cached = [
                record for record in (normalize_collection(item) for item in listed)
                if ID_PATTERN.fullmatch(record.get("id", ""))
            ]
            self._cache.put(key, cached)
        return cached

    def collection(self, collection_id: str) -> Dict[str, Any]:
        path = self._collection_path(collection_id)
        key = (self._origin, "collection", collection_id)
        cached = self._cache.get(key)
        if cached is None:
            payload = self._request("collection", "GET", path, ITEM_MAX_BYTES, collection_id=collection_id)
            if not isinstance(payload, dict):
                raise CatalogError("The catalog's reply could not be read.", "invalid_reply")
            cached = normalize_collection_detail(payload)
            self._cache.put(key, cached)
        return cached

    def _published(self, collection_id: str) -> List[Dict[str, Any]]:
        """The collection's render options as the catalog publishes them, tiler parameters included."""
        path = self._collection_path(collection_id)
        key = (self._origin, "views", collection_id)
        cached = self._cache.get(key)
        if cached is None:
            if self.source == CATALOG_SOURCE_GEOCATALOG:
                payload = self._request(
                    "render_options", "GET", f"{path}/configurations/render-options",
                    RENDER_OPTIONS_MAX_BYTES, collection_id=collection_id,
                )
            else:
                payload = self._request(
                    "render_options", "GET", f"{PUBLIC_DATA_PATH}/mosaic/info", RENDER_OPTIONS_MAX_BYTES,
                    params={"collection": collection_id}, collection_id=collection_id,
                )
                payload = payload.get("renderOptions") if isinstance(payload, dict) else None
            cached = _dicts(payload)
            self._cache.put(key, cached)
        return cached

    def published_views(self, collection_id: str) -> List[Dict[str, Any]]:
        """The collection's published render options, with their tiler parameters left out."""
        return _published_options(self._published(collection_id))

    def _view_parameters(self, collection_id: str, render: str) -> List[Tuple[str, str]]:
        """The tiler parameters of a render preset. They come from this file or from the catalog, never a caller."""
        if self.source == CATALOG_SOURCE_PUBLIC and render != DEFAULT_PRESET:
            preset = RENDER_PRESETS.get(collection_id, {}).get(render)
            if preset is None:
                raise CatalogError("This view of the collection is no longer offered.", "unsupported_view")
            return _preset_parameters(preset)
        for option in self._published(collection_id):
            shown = _published_options([option])
            if shown and (self.source == CATALOG_SOURCE_PUBLIC or shown[0]["id"] == render):
                return parse_view_options(option.get("options"))
        raise CatalogError("This view of the collection is no longer offered.", "unsupported_view")

    def scene_tile(self, collection_id: str, item_id: str, render: str, z: int, x: int, y: int) -> Optional[bytes]:
        """One map tile of one scene as WebP, or None where the scene has no picture."""
        data = PUBLIC_DATA_PATH if self.source == CATALOG_SOURCE_PUBLIC else GEOCATALOG_DATA_PATH
        collection = quote(require_id(collection_id, "collection_id"), safe="")
        item = quote(require_id(item_id, "item_id"), safe="")
        return self._request(
            "tile", "GET",
            f"{data}/collections/{collection}/items/{item}/tiles/WebMercatorQuad/{int(z)}/{int(x)}/{int(y)}@1x.webp",
            TILE_MAX_BYTES, params=self._view_parameters(collection_id, render), collection_id=collection_id,
            picture=True, empty_statuses=NO_TILE_STATUSES,
        )

    def search(self, body: Dict[str, Any], collection_id: str) -> Tuple[List[Dict[str, Any]], bool]:
        """One page of scenes, and whether the catalog has more."""
        payload = self._request(
            "search", "POST", f"{self._stac}/search", SEARCH_MAX_BYTES, body=body, collection_id=collection_id,
        )
        if not isinstance(payload, dict):
            raise CatalogError("The catalog's reply could not be read.", "invalid_reply")
        rows = (normalize_scene(item, collection_id) for item in _dicts(payload.get("features")))
        # The next page's address is not followed; its presence says that there is one.
        more = any(link.get("rel") == "next" for link in _dicts(payload.get("links")))
        return [row for row in rows if row is not None][:body["limit"]], more

    def scenes_by_id(self, collection_id: str, item_ids: List[str]) -> List[Dict[str, Any]]:
        """The named scenes in the order asked for, read in one request. One that isn't there is an error."""
        wanted = [require_id(item_id, "item_ids") for item_id in item_ids]
        found, _more = self.search({
            "collections": [collection_id], "ids": wanted, "limit": len(wanted),
            "fields": {"exclude": ["assets", "links", "geometry"]},
        }, collection_id)
        by_id = {scene["item_id"]: scene for scene in found}
        missing = [item_id for item_id in wanted if item_id not in by_id]
        if missing:
            raise CatalogError(f"The collection has no scene {missing[0]}.", "not_found", 404)
        return [by_id[item_id] for item_id in wanted]

    def scene(self, collection_id: str, item_id: str) -> Dict[str, Any]:
        path = f"{self._collection_path(collection_id)}/items/{quote(require_id(item_id, 'item_id'), safe='')}"
        payload = self._request("scene", "GET", path, ITEM_MAX_BYTES, collection_id=collection_id)
        record = normalize_scene_detail(payload, collection_id) if isinstance(payload, dict) else None
        if record is None:
            raise CatalogError("The catalog's reply could not be read.", "invalid_reply")
        return record

    def probe(self) -> int:
        """Read the collection list past the cache, and return how many collections there are."""
        payload = self._request("connection_test", "GET", f"{self._stac}/collections", COLLECTIONS_MAX_BYTES)
        if not isinstance(payload, dict) or not isinstance(payload.get("collections"), list):
            raise CatalogError("The address answered, but not with a STAC catalog.", "invalid_reply")
        return len(payload["collections"])
