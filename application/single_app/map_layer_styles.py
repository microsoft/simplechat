# map_layer_styles.py
"""Turns a request to color a map file's features into the exact style a data layer stores.

An agent may name only a property. The colors, the values they stand for and the range of a ramp then come
from what the file holds, so a legend never names a value the file doesn't have. ``map_layer_contract``
checks the finished style. This module reads nothing: it is given the properties the stored features list.
"""

import json
from typing import Any, Dict, List, Optional, Sequence

from map_layer_contract import CATEGORY_VALUE_MAX, MAX_COLOR_CATEGORIES, VECTOR_KIND, normalize_layer_changes


DEFAULT_COLOR = "#0072b2"
OTHER_COLOR = "#888780"
# Colors that stay apart for people with the common kinds of color blindness, in the order they are given out.
CATEGORY_COLORS = (
    "#332288", "#d55e00", "#117733", "#cc6677", "#88ccee", "#ddcc77",
    "#aa4499", "#44aa99", "#882255", "#999933", "#0072b2", "#e69f00",
)
# Sequential ramps run from low to high. purple_green has its palest color in the middle.
RAMPS = {
    "yellow_red": ("#ffffb2", "#fecc5c", "#fd8d3c", "#f03b20", "#bd0026"),
    "blue": ("#eff3ff", "#bdd7e7", "#6baed6", "#3182bd", "#08519c"),
    "viridis": ("#440154", "#3b528b", "#21918c", "#5ec962", "#fde725"),
    "purple_green": ("#7b3294", "#c2a5cf", "#f7f7f7", "#a6dba0", "#008837"),
}
DEFAULT_RAMP = "yellow_red"
STYLE_PARTS = ("color", "fill_opacity", "line_width", "color_by")
COLOR_BY_PARTS = ("property", "type", "categories", "ramp", "min", "max", "unit", "other_color")
MAX_NAMED = 40


def _object(value: Any, name: str, allowed: Sequence[str]) -> Dict[str, Any]:
    if value in (None, ""):
        return {}
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"{name} must be a JSON object.") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be a JSON object.")
    unknown = [str(part)[:40] for part in value if part not in allowed]
    if unknown:
        raise ValueError(f"{name} has an unknown part: {unknown[0]}. It can hold {', '.join(allowed)}.")
    return value


def _names(values: Sequence[Any]) -> str:
    shown = ", ".join(str(value) for value in values[:MAX_NAMED])
    return f"{shown} and {len(values) - MAX_NAMED} more" if len(values) > MAX_NAMED else shown or "none"


def find_property(properties: Sequence[Dict[str, Any]], name: Any) -> Dict[str, Any]:
    found = next((item for item in properties if item["name"] == name), None)
    if found is None:
        raise ValueError(f"The file has no property named {name}. It has: {_names([item['name'] for item in properties])}.")
    return found


def _same(left: Any, right: Any) -> bool:
    return isinstance(left, bool) == isinstance(right, bool) and left == right


def _categories(wanted: Any, held: Dict[str, Any]) -> List[Dict[str, Any]]:
    known = held.get("values")
    if wanted is None:
        if not known:
            raise ValueError(
                f"{held['name']} holds too many different values to give each a color. Name up to {MAX_COLOR_CATEGORIES} of "
                "them in categories."
            )
        if len(known) > MAX_COLOR_CATEGORIES:
            raise ValueError(
                f"{held['name']} has {len(known)} different values and a layer shows up to {MAX_COLOR_CATEGORIES}. Name the ones "
                f"that matter in categories. The values are: {_names(known)}."
            )
        wanted = sorted(known, key=lambda value: (str(type(value)), value))
    if not isinstance(wanted, list) or not 1 <= len(wanted) <= MAX_COLOR_CATEGORIES:
        raise ValueError(f"categories must list 1 to {MAX_COLOR_CATEGORIES} values.")
    chosen = []
    for color, entry in zip(CATEGORY_COLORS, wanted):
        entry = entry if isinstance(entry, dict) else {"value": entry}
        if "value" not in entry or set(entry) - {"value", "color"}:
            raise ValueError("Each of categories must be a value, or an object with value and color.")
        value = entry["value"]
        if isinstance(value, str) and len(value) > CATEGORY_VALUE_MAX:
            raise ValueError(f"A category can be up to {CATEGORY_VALUE_MAX} characters.")
        if known and not any(_same(value, item) for item in known):
            raise ValueError(f"No feature has {held['name']} set to {json.dumps(value, ensure_ascii=False)}. The values are: {_names(known)}.")
        chosen.append({"value": value, "color": entry.get("color") or color})
    return chosen


def _limit(value: Any, name: str, default: float) -> float:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number.")
    return value


def _range(wanted: Dict[str, Any], held: Dict[str, Any]) -> Dict[str, Any]:
    if held.get("minimum") is None:
        raise ValueError(f"{held['name']} holds no numbers, so it can't be shown as a range. Use categories.")
    low, high = _limit(wanted.get("min"), "min", held["minimum"]), _limit(wanted.get("max"), "max", held["maximum"])
    if low >= high:
        raise ValueError(f"min must be less than max. {held['name']} runs from {held['minimum']} to {held['maximum']}.")
    ramp = RAMPS.get(wanted.get("ramp") or DEFAULT_RAMP)
    if ramp is None:
        raise ValueError(f"ramp must be one of {', '.join(RAMPS)}.")
    last = len(ramp) - 1
    return {
        "type": "range", "property": held["name"], "min": low, "max": high, "unit": wanted.get("unit") or "",
        "stops": [
            # The ends are the limits themselves, which arithmetic might miss by a hair.
            {"value": low if index == 0 else high if index == last else low + (high - low) * index / last, "color": color}
            for index, color in enumerate(ramp)
        ],
        "other_color": wanted.get("other_color") or OTHER_COLOR,
    }


def _color_by(raw: Any, properties: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    wanted = _object({"property": raw} if isinstance(raw, str) and raw[:1] != "{" else raw, "color_by", COLOR_BY_PARTS)
    if not wanted:
        return None
    held = find_property(properties, wanted.get("property"))
    kind = wanted.get("type")
    if kind is None:
        varies = held["kind"] == "number" and held["minimum"] < held["maximum"]
        kind = "categories" if wanted.get("categories") is not None or not varies else "range"
    if kind == "range":
        return _range(wanted, held)
    if kind != "categories":
        raise ValueError("color_by.type must be categories or range.")
    return {
        "type": "categories", "property": held["name"], "categories": _categories(wanted.get("categories"), held),
        "other_color": wanted.get("other_color") or OTHER_COLOR,
    }


def resolve_style(raw: Any, properties: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """The stored style for what was asked, given what the file's properties hold. Raises ValueError."""
    wanted = _object(raw, "style_json", STYLE_PARTS)
    style = {name: wanted[name] for name in ("fill_opacity", "line_width") if wanted.get(name) is not None}
    style.update({"color": wanted.get("color") or DEFAULT_COLOR, "color_by": _color_by(wanted.get("color_by"), properties)})
    return normalize_layer_changes({"style": style}, VECTOR_KIND)["style"]
