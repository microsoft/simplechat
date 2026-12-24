# map_operations.py
"""The typed changes a map accepts as one instruction: what each may be, and what each may hold.

This file exists twice with the same bytes, in SimpleChat (``application/single_app``) and in the map server
(``application/external_apps/map_server/mapserver``), because the two deploy separately. Change both together:
``functional_tests/test_map_operations.py`` fails when they differ.

The list is closed. An operation with a type or a key it does not know is refused, and so is a value that is too
long or out of range: nothing is trimmed or left out quietly, because whoever asked is told what was changed.
Every problem in a list is reported at once, as a finding with a code, so a caller can correct all of them in one
more attempt. Whether a feature, layer or phase is on the map is for the map server to say; this module never
looks at a map.
"""

import math
import re
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

MAX_OPERATIONS = 40
MAX_ORDERED_LAYERS = 32

LABEL_MAX = 160
DESCRIPTION_MAX = 1000
CATEGORY_MAX = 40
FIELD_LIMIT = 12
FIELD_LABEL_MAX = 60
FIELD_VALUE_MAX = 300
REASON_MAX = 500
PHASE_NAME_MAX = 80
PHASE_DESCRIPTION_MAX = 500
SOURCE_SYSTEM_MAX = 80
SOURCE_RECORD_MAX = 120
OBSERVED_AT_MAX = 64
MAX_VERTICES = 2000
MIN_LINE_WIDTH = 1
MAX_LINE_WIDTH = 12

FEATURE_ID = re.compile(r"F-[0-9]{4,7}")
LAYER_ID = re.compile(r"L-[0-9]{4,7}")
PHASE_ID = re.compile(r"P[0-9]{1,3}")
TILESET_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
COLOR = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})")
CATEGORY = re.compile(r"[a-z0-9_-]+")

# Every code a finding can have. The map server adds the ones that depend on the map.
UNKNOWN_OPERATION = "unknown_operation"
UNKNOWN_FIELD = "unknown_field"
MISSING_FIELD = "missing_field"
INVALID_VALUE = "invalid_value"
OUT_OF_RANGE = "out_of_range"
LIMIT = "limit"
NOT_ON_MAP = "not_on_map"
NOT_ACTIVE = "not_active"
ALREADY_ON_MAP = "already_on_map"
NOT_AVAILABLE = "not_available"
FINDING_CODES = (
    UNKNOWN_OPERATION, UNKNOWN_FIELD, MISSING_FIELD, INVALID_VALUE, OUT_OF_RANGE, LIMIT,
    NOT_ON_MAP, NOT_ACTIVE, ALREADY_ON_MAP, NOT_AVAILABLE,
)


class _Refused(ValueError):
    def __init__(self, field: str, code: str, message: str):
        super().__init__(message)
        self.field = field
        self.code = code


def finding(index: Optional[int], operation_type: str, field: str, code: str, message: str) -> Dict[str, Any]:
    """Why one operation, or the whole list when ``index`` is None, can't be applied. Safe to show."""
    return {"index": index, "type": operation_type, "field": field, "code": code, "message": message}


def _keys(value: Any, where: str, required: Sequence[str], optional: Sequence[str] = ()) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise _Refused(where, INVALID_VALUE, f"{where} must be an object.")
    for key in value:
        if key not in required and key not in optional:
            name = str(key)[:40]
            raise _Refused(name, UNKNOWN_FIELD, f"{where} can't have {name}.")
    for key in required:
        if key not in value:
            raise _Refused(key, MISSING_FIELD, f"{where} needs {key}.")
    return value


def _text(maximum: int, *, required: bool = False, multiline: bool = False) -> Callable[[Any, str], str]:
    def read(value: Any, field: str) -> str:
        if not isinstance(value, str):
            raise _Refused(field, INVALID_VALUE, f"{field} must be text.")
        text = value.strip() if multiline else " ".join(value.split())
        if required and not text:
            raise _Refused(field, MISSING_FIELD, f"{field} can't be empty.")
        if len(text) > maximum:
            raise _Refused(field, OUT_OF_RANGE, f"{field} can be up to {maximum} characters.")
        return text
    return read


def _id(pattern: "re.Pattern[str]", example: str) -> Callable[[Any, str], str]:
    def read(value: Any, field: str) -> str:
        if not isinstance(value, str) or pattern.fullmatch(value) is None:
            raise _Refused(field, INVALID_VALUE, f"{field} must be an ID such as {example}.")
        return value
    return read


def _number(value: Any, field: str, minimum: float, maximum: float, name: str = "") -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise _Refused(field, INVALID_VALUE, f"{name or field} must be a number.")
    if not minimum <= value <= maximum:
        raise _Refused(field, OUT_OF_RANGE, f"{name or field} must be between {minimum:g} and {maximum:g}.")
    return value


def _color(value: Any, field: str) -> str:
    if not isinstance(value, str) or COLOR.fullmatch(value) is None:
        raise _Refused(field, INVALID_VALUE, f"{field} must be a color such as #0d6efd.")
    return value


def _category(value: Any, field: str) -> str:
    text = _text(CATEGORY_MAX, required=True)(value, field).lower().replace(" ", "_")
    if CATEGORY.fullmatch(text) is None:
        raise _Refused(field, INVALID_VALUE, f"{field} can hold letters, numbers, spaces, - and _.")
    return text


def _fields(value: Any, field: str) -> List[Dict[str, str]]:
    if not isinstance(value, list):
        raise _Refused(field, INVALID_VALUE, f"{field} must be a list of labels and values.")
    if len(value) > FIELD_LIMIT:
        raise _Refused(field, LIMIT, f"{field} can hold up to {FIELD_LIMIT} entries.")
    result = []
    for entry in value:
        item = _keys(entry, field, ("label", "value"))
        result.append({
            "label": _text(FIELD_LABEL_MAX, required=True)(item["label"], f"{field}.label"),
            "value": _text(FIELD_VALUE_MAX, required=True)(item["value"], f"{field}.value"),
        })
    return result


def _style(value: Any, field: str) -> Dict[str, Any]:
    style = _keys(value, field, (), ("color", "fill_color", "line_width"))
    result: Dict[str, Any] = {
        name: _color(style[name], f"{field}.{name}") for name in ("color", "fill_color") if name in style
    }
    if "line_width" in style:
        result["line_width"] = int(_number(style["line_width"], f"{field}.line_width", MIN_LINE_WIDTH, MAX_LINE_WIDTH))
    return result


def _observed_at(value: Any, field: str) -> str:
    text = _text(OBSERVED_AT_MAX, required=True)(value, field)
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise _Refused(field, INVALID_VALUE, f"{field} must be an ISO 8601 date and time.") from exc
    return text


def _source(value: Any, field: str) -> Dict[str, str]:
    source = _keys(value, field, ("system",), ("record_id",))
    result = {"system": _text(SOURCE_SYSTEM_MAX, required=True)(source["system"], f"{field}.system")}
    if "record_id" in source:
        result["record_id"] = _text(SOURCE_RECORD_MAX, required=True)(source["record_id"], f"{field}.record_id")
    return result


def _position(value: Any, field: str) -> List[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise _Refused(field, INVALID_VALUE, f"{field} must hold [longitude, latitude] pairs.")
    longitude, latitude = _number(value[0], field, -180, 180, "Longitude"), _number(value[1], field, -90, 90, "Latitude")
    return [round(longitude, 6), round(latitude, 6)]


def _line(value: Any, field: str) -> List[List[float]]:
    if not isinstance(value, (list, tuple)):
        raise _Refused(field, INVALID_VALUE, f"{field} must hold [longitude, latitude] pairs.")
    if len(value) > MAX_VERTICES:
        raise _Refused(field, LIMIT, f"{field} can hold up to {MAX_VERTICES} points.")
    return [_position(point, field) for point in value]


def normalize_geometry(value: Any, field: str = "geometry") -> Dict[str, Any]:
    """A point, a path or an area without holes, as GeoJSON in [longitude, latitude] order."""
    geometry = _keys(value, field, ("type", "coordinates"))
    kind, coordinates = geometry["type"], geometry["coordinates"]
    if kind == "Point":
        return {"type": kind, "coordinates": _position(coordinates, field)}
    if kind == "LineString":
        points = _line(coordinates, field)
        if len(points) < 2:
            raise _Refused(field, INVALID_VALUE, "A path needs at least two points.")
        return {"type": kind, "coordinates": points}
    if kind == "Polygon":
        if not isinstance(coordinates, (list, tuple)) or len(coordinates) != 1:
            raise _Refused(field, INVALID_VALUE, "An area needs one ring of points, without holes.")
        points = _line(coordinates[0], field)
        if len({tuple(point) for point in points}) < 3:
            raise _Refused(field, INVALID_VALUE, "An area needs at least three distinct points.")
        if points[0] != points[-1]:
            points.append(list(points[0]))
        return {"type": kind, "coordinates": [points]}
    raise _Refused(field, INVALID_VALUE, f"{field}.type must be Point, LineString or Polygon.")


def _visible(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise _Refused(field, INVALID_VALUE, f"{field} must be true or false.")
    return value


def _opacity(value: Any, field: str) -> float:
    return round(_number(value, field, 0, 1), 2)


def _layer_order(value: Any, field: str) -> List[str]:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_ORDERED_LAYERS:
        raise _Refused(field, INVALID_VALUE, f"{field} must list every imagery layer, from the bottom one up.")
    order = [_id(LAYER_ID, "L-0001")(item, field) for item in value]
    if len(set(order)) != len(order):
        raise _Refused(field, INVALID_VALUE, f"{field} names a layer twice.")
    return order


_FEATURE_DETAILS: Dict[str, Callable[[Any, str], Any]] = {
    "description": _text(DESCRIPTION_MAX, multiline=True),
    "category": _category,
    "fields": _fields,
    "style": _style,
    "observed_at": _observed_at,
}
_FEATURE_CHANGES: Dict[str, Callable[[Any, str], Any]] = {
    "geometry": normalize_geometry,
    "label": _text(LABEL_MAX, required=True),
    **_FEATURE_DETAILS,
}


def _changes(value: Any, field: str) -> Dict[str, Any]:
    changes = _keys(value, field, (), tuple(_FEATURE_CHANGES))
    if not changes:
        raise _Refused(field, MISSING_FIELD, f"{field} must name at least one of {', '.join(_FEATURE_CHANGES)}.")
    return {name: _FEATURE_CHANGES[name](item, name) for name, item in changes.items()}


_REASON = _text(REASON_MAX, required=True)
# Each operation's required fields, then its optional ones.
_OPERATIONS: Dict[str, Tuple[Dict[str, Callable[[Any, str], Any]], Dict[str, Callable[[Any, str], Any]]]] = {
    "add_feature": (
        {"geometry": normalize_geometry, "label": _FEATURE_CHANGES["label"]}, {**_FEATURE_DETAILS, "source": _source},
    ),
    "update_feature": ({"feature_id": _id(FEATURE_ID, "F-0001"), "changes": _changes}, {}),
    "retract_feature": ({"feature_id": _id(FEATURE_ID, "F-0001"), "reason": _REASON}, {}),
    "set_basemap": ({"basemap": _id(TILESET_ID, "microsoft.base.road")}, {}),
    "set_layer_visibility": ({"layer_id": _id(LAYER_ID, "L-0001"), "visible": _visible}, {}),
    "set_layer_opacity": ({"layer_id": _id(LAYER_ID, "L-0001"), "opacity": _opacity}, {}),
    "reorder_layers": ({"order": _layer_order}, {}),
    "remove_layer": ({"layer_id": _id(LAYER_ID, "L-0001"), "reason": _REASON}, {}),
    "start_phase": (
        {"name": _text(PHASE_NAME_MAX, required=True)},
        {"description": _text(PHASE_DESCRIPTION_MAX, multiline=True), "color": _color},
    ),
    "rename_phase": ({"phase_id": _id(PHASE_ID, "P1"), "name": _text(PHASE_NAME_MAX, required=True)}, {}),
}
OPERATION_TYPES = tuple(_OPERATIONS)


# A style that only one kind of feature draws. The map server checks an update, because it knows the kind.
_STYLE_KINDS = {"line_width": "LineString", "fill_color": "Polygon"}


def _normalize_operation(raw: Dict[str, Any]) -> Dict[str, Any]:
    required, optional = _OPERATIONS[raw["type"]]
    fields = _keys(raw, raw["type"], ("type", *required), tuple(optional))
    readers = {**required, **optional}
    operation = {"type": raw["type"], **{name: readers[name](value, name) for name, value in fields.items() if name != "type"}}
    if raw["type"] == "add_feature":
        for name, kind in _STYLE_KINDS.items():
            if name in operation.get("style", {}) and operation["geometry"]["type"] != kind:
                raise _Refused("style", INVALID_VALUE, f"Only {'a path' if kind == 'LineString' else 'an area'} can have {name}.")
    return operation


def normalize_operations(raw: Any) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """The operations in the form the map server applies, and a finding for each one that can't be.

    The two lists go together only when the findings are empty: a list with a finding is never applied in part.
    """
    if not isinstance(raw, list) or not raw:
        return [], [finding(None, "", "operations", MISSING_FIELD, "Send at least one operation.")]
    if len(raw) > MAX_OPERATIONS:
        return [], [finding(None, "", "operations", LIMIT, f"One instruction can make up to {MAX_OPERATIONS} changes.")]
    operations: List[Dict[str, Any]] = []
    findings: List[Dict[str, Any]] = []
    for index, item in enumerate(raw):
        operation_type = item.get("type") if isinstance(item, dict) else None
        if not isinstance(operation_type, str) or operation_type not in _OPERATIONS:
            name = operation_type[:40] if isinstance(operation_type, str) else ""
            findings.append(finding(
                index, name, "type", UNKNOWN_OPERATION, f"An operation's type must be one of {', '.join(OPERATION_TYPES)}.",
            ))
            continue
        try:
            operations.append(_normalize_operation(item))
        except _Refused as exc:
            findings.append(finding(index, operation_type, exc.field, exc.code, str(exc)))
    return operations, findings
