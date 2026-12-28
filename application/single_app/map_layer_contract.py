# map_layer_contract.py
"""The layer contract: the one shape a map layer has wherever it is written, stored or drawn.

This file exists twice with the same bytes, in SimpleChat (``application/single_app``) and in the map server
(``application/external_apps/map_server/mapserver``), because the two deploy separately. Change both together:
``functional_tests/test_map_layer_contract.py`` fails when they differ. The readers in the browser are checked
against the same case file as this one.

There are two kinds. A ``raster`` layer is imagery from a catalog, or an uploaded GeoTIFF. A ``vector`` layer, called
a data layer, is the features of a map file, uploaded or saved in a conversation: it holds which file and how to draw
it, and never the features themselves.

A layer never holds an address. A raster ``source`` names an action, a collection, a scene and a render preset, or a
document and how to draw it. A vector one names a document, or a file and its conversation, and a layer in it. Each is
an id that cannot hold ``:`` or ``/``. Whoever draws the layer builds the address in code from those ids.
Keys are closed: a layer with a key this contract does not know is refused, not trimmed.
"""

import math
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

RASTER_KIND = "raster"
VECTOR_KIND = "vector"
LAYER_KINDS = (RASTER_KIND, VECTOR_KIND)
# What people call each kind.
LAYER_KIND_NAMES = {RASTER_KIND: "imagery layer", VECTOR_KIND: "data layer"}
SOURCE_PLANETARY_COMPUTER = "planetary_computer"
SOURCE_GEOCATALOG = "geocatalog"
SOURCE_UPLOADED_RASTER = "uploaded_raster"
CATALOG_SOURCE_TYPES = (SOURCE_PLANETARY_COMPUTER, SOURCE_GEOCATALOG)
ACTION_SCOPES = ("global", "group", "personal")
SOURCE_UPLOADED_VECTOR = "uploaded_vector"
SOURCE_GENERATED_VECTOR = "generated_vector"
VECTOR_SOURCE_TYPES = (SOURCE_UPLOADED_VECTOR, SOURCE_GENERATED_VECTOR)
DOCUMENT_SCOPES = ("personal", "group", "public")
RASTER_RENDERS = ("natural", "grey", "viridis", "magma", "terrain")
MAX_RASTER_BAND = 1024

LAYER_TITLE_MAX = 160
ATTRIBUTION_MAX = 200
MAX_LAYER_ZOOM = 22
MAX_LAYER_ORDER = 9999
MIN_MOSAIC_ITEMS = 2
MAX_MOSAIC_ITEMS = 10
MIN_LEGEND_STOPS = 2
MAX_LEGEND_STOPS = 16
MAX_LEGEND_CLASSES = 64
LEGEND_CLASS_NAME_MAX = 80
LEGEND_UNIT_MAX = 40
PROPERTY_NAME_MAX = 128
MAX_COLOR_CATEGORIES = 12
CATEGORY_VALUE_MAX = 80
LINE_WIDTH_RANGE = (1, 8)
MAX_LAYER_FEATURES = 100_000
MAX_LAYER_VERTICES = 5_000_000

LAYER_ID_PATTERN = re.compile(r"L-[0-9]{4,7}")
SOURCE_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
# A GeoCatalog's own render options can have spaces in their ids.
RENDER_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}")
LEGEND_COLOR_PATTERN = re.compile(r"#[0-9a-fA-F]{6}")
# A layer's place in its file, as the stored features name it: l0, l1 and so on. Its own name is only ever a title.
LAYER_KEY_PATTERN = re.compile(r"l[0-9]{1,6}")

DATE_FIELDS = ("acquired_at", "acquired_from", "acquired_to")
RASTER_FIELDS = (
    "kind", "title", "source", *DATE_FIELDS, "bounds", "min_zoom", "max_zoom",
    "opacity", "visible", "order", "attribution", "legend",
)
VECTOR_FIELDS = (
    "kind", "title", "source", "bounds", "feature_count", "vertex_count", "style", "label_property",
    "opacity", "visible", "order",
)
LAYER_FIELDS = (*RASTER_FIELDS, *(name for name in VECTOR_FIELDS if name not in RASTER_FIELDS))
# What may change after a layer is made. An image's source, dates, bounds and legend describe the picture, so they
# may not. The colors of a data layer are chosen for it, so they may.
CHANGEABLE_FIELDS = {
    RASTER_KIND: ("title", "opacity", "visible", "order"),
    VECTOR_KIND: ("title", "opacity", "visible", "order", "style", "label_property"),
}


class LayerContractError(ValueError):
    """A layer breaks the contract. The message names the field and is safe to show."""


def _object(value: Any, where: str, required: Sequence[str], optional: Sequence[str] = ()) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise LayerContractError(f"{where} must be an object.")
    unknown = [str(key)[:40] for key in value if key not in required and key not in optional]
    if unknown:
        raise LayerContractError(f"{where} has a field it can't have: {unknown[0]}.")
    missing = [key for key in required if key not in value]
    if missing:
        raise LayerContractError(f"{where} needs {missing[0]}.")
    return value


def _number(value: Any, where: str, minimum: Optional[float] = None, maximum: Optional[float] = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise LayerContractError(f"{where} must be a number.")
    if (minimum is not None and value < minimum) or (maximum is not None and value > maximum):
        raise LayerContractError(f"{where} must be between {minimum:g} and {maximum:g}.")
    return value


def _integer(value: Any, where: str, minimum: int, maximum: int) -> int:
    number = _number(value, where, minimum, maximum)
    if number != int(number):
        raise LayerContractError(f"{where} must be a whole number.")
    return int(number)


def _text(value: Any, where: str, maximum: int, *, required: bool = True) -> str:
    if not isinstance(value, str):
        raise LayerContractError(f"{where} must be text.")
    text = " ".join(value.split())
    if required and not text:
        raise LayerContractError(f"{where} can't be empty.")
    if len(text) > maximum:
        raise LayerContractError(f"{where} can be up to {maximum} characters.")
    return text


def _source_id(value: Any, where: str, pattern: "re.Pattern[str]" = SOURCE_ID_PATTERN) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise LayerContractError(f"{where} isn't a valid id.")
    return value


def _moment(value: Any, where: str) -> str:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else None
        if parsed is None or parsed.tzinfo is None:
            raise ValueError
        return parsed.astimezone(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds") + "Z"
    except (ValueError, OverflowError) as exc:
        raise LayerContractError(f"{where} must be an ISO 8601 date and time with a time zone.") from exc


def _dates(raw: Dict[str, Any], *, mosaic: bool) -> Dict[str, str]:
    """One moment, or a range, or neither. A mosaic covers several scenes, so it never has one moment."""
    dates = {name: _moment(raw[name], name) for name in DATE_FIELDS if raw.get(name) is not None}
    if "acquired_at" in dates and (mosaic or len(dates) > 1):
        raise LayerContractError("A layer has acquired_at, or acquired_from and acquired_to. A mosaic has the range.")
    if len(dates) == 1 and "acquired_at" not in dates:
        raise LayerContractError("acquired_from and acquired_to go together.")
    if len(dates) == 2 and dates["acquired_from"] > dates["acquired_to"]:
        raise LayerContractError("acquired_from can't be after acquired_to.")
    return dates


def _choice(value: Any, where: str, choices: Sequence[str]) -> str:
    if not isinstance(value, str) or value not in choices:
        raise LayerContractError(f"{where} must be one of {', '.join(choices)}.")
    return value


def _uploaded_raster_source(raw: Dict[str, Any]) -> Dict[str, Any]:
    """An uploaded GeoTIFF: the document, which kind of workspace holds it, and the bands and colors to draw."""
    source = _object(raw, "source", ("type", "document_id", "document_scope", "render", "bands"))
    scope = _choice(source["document_scope"], "source.document_scope", DOCUMENT_SCOPES)
    render, bands = _choice(source["render"], "source.render", RASTER_RENDERS), source["bands"]
    # Three bands are red, green and blue. One is drawn with a ramp, or with the colors the file gives its classes.
    if not isinstance(bands, list) or len(bands) not in ((1, 3) if render == "natural" else (1,)):
        raise LayerContractError("source.bands must list one band, or three for natural.")
    return {
        "type": SOURCE_UPLOADED_RASTER,
        "document_id": _source_id(source["document_id"], "source.document_id"),
        "document_scope": scope,
        "render": render,
        "bands": [_integer(band, "source.bands", 1, MAX_RASTER_BAND) for band in bands],
    }


def is_vector_source(source: Any) -> bool:
    return isinstance(source, dict) and source.get("type") in VECTOR_SOURCE_TYPES


def normalize_vector_source(raw: Any) -> Dict[str, Any]:
    """Where a data layer's features come from, and a layer in it.

    Either a document and which kind of workspace holds it, or a file an action saved and the conversation it is in.
    """
    source_type = raw.get("type") if isinstance(raw, dict) else None
    if source_type == SOURCE_GENERATED_VECTOR:
        source = _object(raw, "source", ("type", "conversation_id", "file_id", "layer_key"))
        return {
            "type": SOURCE_GENERATED_VECTOR,
            "conversation_id": _source_id(source["conversation_id"], "source.conversation_id"),
            "file_id": _source_id(source["file_id"], "source.file_id"),
            "layer_key": _source_id(source["layer_key"], "source.layer_key", LAYER_KEY_PATTERN),
        }
    if source_type != SOURCE_UPLOADED_VECTOR:
        raise LayerContractError(f"source.type must be one of {', '.join(VECTOR_SOURCE_TYPES)} for a data layer.")
    source = _object(raw, "source", ("type", "document_id", "document_scope", "layer_key"))
    return {
        "type": SOURCE_UPLOADED_VECTOR,
        "document_id": _source_id(source["document_id"], "source.document_id"),
        "document_scope": _choice(source["document_scope"], "source.document_scope", DOCUMENT_SCOPES),
        "layer_key": _source_id(source["layer_key"], "source.layer_key", LAYER_KEY_PATTERN),
    }


def normalize_layer_source(raw: Any) -> Dict[str, Any]:
    """Where a layer's pictures come from: an action, a collection, a scene or a set of scenes, and a preset.

    Or an uploaded raster, which has fields of its own.
    """
    source_type = raw.get("type") if isinstance(raw, dict) else None
    if source_type == SOURCE_UPLOADED_RASTER:
        return _uploaded_raster_source(raw)
    if source_type not in CATALOG_SOURCE_TYPES:
        raise LayerContractError(f"source.type must be one of {', '.join((*CATALOG_SOURCE_TYPES, SOURCE_UPLOADED_RASTER))}.")
    source = _object(
        raw, "source",
        ("type", "action_id", "action_scope", "collection", "render"),
        ("action_owner_id", "item", "items"),
    )
    scope = source["action_scope"]
    if scope not in ACTION_SCOPES:
        raise LayerContractError(f"source.action_scope must be one of {', '.join(ACTION_SCOPES)}.")
    # A global action has no owner. Any other can only be found again through the person or group it belongs to.
    if (scope == "global") != (source.get("action_owner_id") is None):
        raise LayerContractError("source.action_owner_id goes with a group or personal action, and only with those.")
    if (source.get("item") is None) == (source.get("items") is None):
        raise LayerContractError("source needs either item or items.")

    result: Dict[str, Any] = {
        "type": source_type,
        "action_id": _source_id(source["action_id"], "source.action_id"),
        "action_scope": scope,
    }
    if scope != "global":
        result["action_owner_id"] = _source_id(source["action_owner_id"], "source.action_owner_id")
    result["collection"] = _source_id(source["collection"], "source.collection")
    if source.get("items") is None:
        result["item"] = _source_id(source["item"], "source.item")
    else:
        items = source["items"]
        if not isinstance(items, list) or not MIN_MOSAIC_ITEMS <= len(items) <= MAX_MOSAIC_ITEMS:
            raise LayerContractError(f"source.items must list {MIN_MOSAIC_ITEMS} to {MAX_MOSAIC_ITEMS} scenes.")
        result["items"] = [_source_id(item, "source.items") for item in items]
        if len(set(result["items"])) != len(items):
            raise LayerContractError("source.items names a scene twice.")
    result["render"] = _source_id(source["render"], "source.render", RENDER_PATTERN)
    return result


def normalize_layer_bounds(raw: Any) -> List[float]:
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        raise LayerContractError("bounds must be [west, south, east, north].")
    limits = (180, 90, 180, 90)
    west, south, east, north = (
        round(_number(value, "bounds", -limit, limit), 6) for value, limit in zip(raw, limits)
    )
    if west >= east or south >= north:
        raise LayerContractError("bounds must be [west, south, east, north], with west < east and south < north.")
    return [west, south, east, north]


def _color(value: Any, where: str) -> str:
    if not isinstance(value, str) or LEGEND_COLOR_PATTERN.fullmatch(value) is None:
        raise LayerContractError(f"{where} must be a color such as #1a9850.")
    return value.lower()


def _entries(value: Any, where: str, minimum: int, maximum: int) -> List[Any]:
    if not isinstance(value, list) or not minimum <= len(value) <= maximum:
        raise LayerContractError(f"{where} must have {minimum} to {maximum} entries.")
    return value


def _stops(raw: Any, where: str, low: float, high: float) -> List[Dict[str, Any]]:
    stops = []
    for entry in _entries(raw, where, MIN_LEGEND_STOPS, MAX_LEGEND_STOPS):
        stop = _object(entry, where, ("value", "color"))
        stops.append({
            "value": _number(stop["value"], f"{where}.value", low, high),
            "color": _color(stop["color"], f"{where}.color"),
        })
    if any(left["value"] >= right["value"] for left, right in zip(stops, stops[1:])):
        raise LayerContractError(f"{where} must rise in value.")
    return stops


def normalize_legend(raw: Any) -> Optional[Dict[str, Any]]:
    """What the colors mean: a ramp over a range, or a list of named classes. None when they need no key."""
    if raw is None:
        return None
    legend_type = raw.get("type") if isinstance(raw, dict) else None
    if legend_type == "ramp":
        legend = _object(raw, "legend", ("type", "min", "max", "stops"), ("unit",))
        low, high = _number(legend["min"], "legend.min"), _number(legend["max"], "legend.max")
        if low >= high:
            raise LayerContractError("legend.min must be less than legend.max.")
        stops = _stops(legend["stops"], "legend.stops", low, high)
        unit = _text(legend.get("unit") or "", "legend.unit", LEGEND_UNIT_MAX, required=False)
        return {"type": "ramp", "min": low, "max": high, "unit": unit, "stops": stops}
    if legend_type == "classes":
        legend = _object(raw, "legend", ("type", "classes"))
        classes = []
        for entry in _entries(legend["classes"], "legend.classes", 1, MAX_LEGEND_CLASSES):
            item = _object(entry, "legend.classes", ("value", "name", "color"))
            classes.append({
                "value": _number(item["value"], "legend.classes.value"),
                "name": _text(item["name"], "legend.classes.name", LEGEND_CLASS_NAME_MAX),
                "color": _color(item["color"], "legend.classes.color"),
            })
        return {"type": "classes", "classes": classes}
    raise LayerContractError("legend.type must be ramp or classes.")


def _property_name(value: Any, where: str) -> str:
    """A property's name exactly as the file has it, so it isn't tidied the way a title is."""
    if not isinstance(value, str) or not value.strip() or len(value) > PROPERTY_NAME_MAX:
        raise LayerContractError(f"{where} must be a property name of up to {PROPERTY_NAME_MAX} characters.")
    return value


def _category_value(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        if not value or len(value) > CATEGORY_VALUE_MAX:
            raise LayerContractError(f"style.color_by.categories.value can be up to {CATEGORY_VALUE_MAX} characters.")
        return value
    return _number(value, "style.color_by.categories.value")


def _color_by(raw: Any) -> Optional[Dict[str, Any]]:
    """How the features are colored by a property: a color for each value, or a ramp over a range of numbers."""
    if raw is None:
        return None
    where = "style.color_by"
    if isinstance(raw, dict) and raw.get("type") == "categories":
        rule = _object(raw, where, ("type", "property", "categories", "other_color"))
        categories = []
        for entry in _entries(rule["categories"], f"{where}.categories", 1, MAX_COLOR_CATEGORIES):
            item = _object(entry, f"{where}.categories", ("value", "color"))
            categories.append({
                "value": _category_value(item["value"]), "color": _color(item["color"], f"{where}.categories.color"),
            })
        # True and 1 are equal in Python and two values in a file.
        if len({(isinstance(item["value"], bool), item["value"]) for item in categories}) != len(categories):
            raise LayerContractError(f"{where}.categories names a value twice.")
        return {
            "type": "categories", "property": _property_name(rule["property"], f"{where}.property"),
            "categories": categories, "other_color": _color(rule["other_color"], f"{where}.other_color"),
        }
    if isinstance(raw, dict) and raw.get("type") == "range":
        rule = _object(raw, where, ("type", "property", "min", "max", "stops", "other_color"), ("unit",))
        low, high = _number(rule["min"], f"{where}.min"), _number(rule["max"], f"{where}.max")
        if low >= high:
            raise LayerContractError(f"{where}.min must be less than {where}.max.")
        return {
            "type": "range", "property": _property_name(rule["property"], f"{where}.property"),
            "min": low, "max": high, "unit": _text(rule.get("unit") or "", f"{where}.unit", LEGEND_UNIT_MAX, required=False),
            "stops": _stops(rule["stops"], f"{where}.stops", low, high),
            "other_color": _color(rule["other_color"], f"{where}.other_color"),
        }
    raise LayerContractError(f"{where}.type must be categories or range.")


def normalize_vector_style(raw: Any) -> Dict[str, Any]:
    """How a data layer is drawn: one color, or colors by a property. What the legend shows is read from here."""
    style = _object(raw, "style", ("color",), ("fill_opacity", "line_width", "color_by"))
    return {
        "color": _color(style["color"], "style.color"),
        "fill_opacity": round(_number(style.get("fill_opacity", 0.25), "style.fill_opacity", 0, 1), 2),
        "line_width": _number(style.get("line_width", 2), "style.line_width", *LINE_WIDTH_RANGE),
        "color_by": _color_by(style.get("color_by")),
    }


def _label_property(value: Any) -> Optional[str]:
    return None if value is None else _property_name(value, "label_property")


def _opacity(value: Any) -> float:
    return round(_number(value, "opacity", 0, 1), 2)


def _visible(value: Any) -> bool:
    if not isinstance(value, bool):
        raise LayerContractError("visible must be true or false.")
    return value


def _order(value: Any) -> int:
    return _integer(value, "order", 0, MAX_LAYER_ORDER)


def normalize_layer(raw: Any) -> Dict[str, Any]:
    """A new layer in its stored form, without the id the map gives it.

    ``order`` is None when the caller leaves it out, and the map then puts the layer on top.
    """
    if isinstance(raw, dict) and raw.get("kind") == VECTOR_KIND:
        return _normalize_vector_layer(raw)
    layer = _object(raw, "layer", ("title", "source", "bounds"), RASTER_FIELDS)
    _choice(layer.get("kind", RASTER_KIND), "kind", LAYER_KINDS)
    source = normalize_layer_source(layer["source"])
    min_zoom = _integer(layer.get("min_zoom", 0), "min_zoom", 0, MAX_LAYER_ZOOM)
    max_zoom = _integer(layer.get("max_zoom", MAX_LAYER_ZOOM), "max_zoom", 0, MAX_LAYER_ZOOM)
    if min_zoom > max_zoom:
        raise LayerContractError("min_zoom can't be more than max_zoom.")
    return {
        "kind": RASTER_KIND,
        "title": _text(layer["title"], "title", LAYER_TITLE_MAX),
        "source": source,
        **_dates(layer, mosaic="items" in source),
        "bounds": normalize_layer_bounds(layer["bounds"]),
        "min_zoom": min_zoom,
        "max_zoom": max_zoom,
        "opacity": _opacity(layer.get("opacity", 1)),
        "visible": _visible(layer.get("visible", True)),
        "order": None if layer.get("order") is None else _order(layer["order"]),
        "attribution": _text(layer.get("attribution", ""), "attribution", ATTRIBUTION_MAX, required=False),
        "legend": normalize_legend(layer.get("legend")),
    }


def _normalize_vector_layer(raw: Any) -> Dict[str, Any]:
    layer = _object(
        raw, "layer", ("kind", "title", "source", "bounds", "feature_count", "vertex_count", "style"), VECTOR_FIELDS,
    )
    return {
        "kind": VECTOR_KIND,
        "title": _text(layer["title"], "title", LAYER_TITLE_MAX),
        "source": normalize_vector_source(layer["source"]),
        "bounds": normalize_layer_bounds(layer["bounds"]),
        "feature_count": _integer(layer["feature_count"], "feature_count", 1, MAX_LAYER_FEATURES),
        "vertex_count": _integer(layer["vertex_count"], "vertex_count", 1, MAX_LAYER_VERTICES),
        "style": normalize_vector_style(layer["style"]),
        "label_property": _label_property(layer.get("label_property")),
        "opacity": _opacity(layer.get("opacity", 1)),
        "visible": _visible(layer.get("visible", True)),
        "order": None if layer.get("order") is None else _order(layer["order"]),
    }


def normalize_layer_changes(raw: Any, kind: str = VECTOR_KIND) -> Dict[str, Any]:
    """The changes to an existing layer. What may change depends on its kind.

    Without ``kind`` whatever any layer may change is accepted, for a caller that only passes the changes on.
    """
    allowed = CHANGEABLE_FIELDS[kind]
    changes = _object(raw, "changes", (), allowed)
    if not changes:
        raise LayerContractError(f"changes must name at least one of {', '.join(allowed)}.")
    readers = {
        "style": normalize_vector_style,
        "label_property": _label_property,
        "title": lambda value: _text(value, "title", LAYER_TITLE_MAX),
        "opacity": _opacity,
        "visible": _visible,
        "order": _order,
    }
    return {name: readers[name](value) for name, value in changes.items()}
