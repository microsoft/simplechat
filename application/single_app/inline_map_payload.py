# inline_map_payload.py
"""A map inside an answer: its features, typed changes to it, and which of its versions is shown.

An answer's map is the ``map_payload`` an action returned, stored whole in an artifact record of the conversation.
Editing it never touches that record. Each version is a record of its own beside it, and one history record says which
is kept. ``use_kept_versions`` puts the kept one in the citation wherever a conversation's artifacts are read, so the
chat, the model's history and an export all see the same map.

A version is stored without its tile address, because that carries a sign-in token. The address comes from the answer's
own record each time, with the version's basemap put in.
"""

import copy
import json
from typing import Any, Dict, List, Mapping, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from map_operations import (
    INVALID_VALUE,
    LIMIT,
    NOT_ACTIVE,
    NOT_AVAILABLE,
    NOT_ON_MAP,
    finding,
)

MAP_RENDER_TYPE = "azure_maps_openlayers"
KIND_HISTORY = "map_history"
KIND_VERSION = "map_version"
INLINE_BASEMAPS = ("microsoft.base.road", "microsoft.imagery")
MAX_PAYLOAD_LENGTH = 400_000
MAX_FEATURES = 1000
DEFAULT_COLOR = "#0d6efd"
DEFAULT_FILL = "rgba(13, 110, 253, 0.20)"
SHAPES = (("markers", "point"), ("paths", "path"), ("areas", "area"))
_LIST_OF_KIND = {kind: name for name, kind in SHAPES}
_KIND_OF_GEOMETRY = {"Point": "point", "LineString": "path", "Polygon": "area"}
_STYLES = {"point": ("color",), "path": ("color", "line_width"), "area": ("color", "fill_color")}


def owning_artifact_id(record_id: str) -> str:
    """The stored result a record belongs to: a map's version belongs to the map, any other record to itself."""
    return record_id.split("_map_", 1)[0]


def map_result(citation: Any) -> Optional[Dict[str, Any]]:
    """The map a citation's tool call returned, or None when it isn't one."""
    result = citation.get("function_result") if isinstance(citation, Mapping) else None
    if isinstance(result, str) and MAP_RENDER_TYPE in result:
        try:
            result = json.loads(result)
        except ValueError:
            return None
    usable = isinstance(result, dict) and result.get("render_type") == MAP_RENDER_TYPE and isinstance(result.get("map_payload"), dict)
    return result if usable else None


def editable_payload(payload: Mapping[str, Any]) -> Dict[str, Any]:
    """A copy to change: without the tile address, and with an ID on every feature that stays with it."""
    edited = {name: copy.deepcopy(value) for name, value in payload.items() if name != "tile_url_template"}
    sequence = int(edited.get("feature_seq") or 0)
    for name, _kind in SHAPES:
        edited[name] = [item for item in edited.get(name) or [] if isinstance(item, dict)]
        for item in edited[name]:
            if not item.get("feature_id"):
                sequence += 1
                item["feature_id"] = f"F-{sequence:04d}"
    edited["feature_seq"] = sequence
    return edited


def _geometry(item: Mapping[str, Any], kind: str) -> Dict[str, Any]:
    if kind == "point":
        return {"type": "Point", "coordinates": [item["longitude"], item["latitude"]]}
    if kind == "path":
        return {"type": "LineString", "coordinates": item["coordinates"]}
    return {"type": "Polygon", "coordinates": [item["coordinates"]]}


def read_features(payload: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """The features of an editable payload in the shape the shared map server lists them."""
    return [
        {
            "id": item["feature_id"], "kind": kind, "label": str(item.get("label") or ""), "geometry": _geometry(item, kind),
            "category": str(item.get("category") or ""), "description": str(item.get("description") or ""),
            "fields": item.get("fields") or [], "source": item.get("source"), "observed_at": item.get("observed_at"),
            "style": {"color": item.get("color") or item.get("stroke_color")}, "phase_id": "",
        }
        for name, kind in SHAPES for item in payload.get(name) or []
    ]


def _set_geometry(item: Dict[str, Any], geometry: Mapping[str, Any]) -> None:
    coordinates = geometry["coordinates"]
    if geometry["type"] == "Point":
        item["longitude"], item["latitude"] = coordinates
    else:
        item["coordinates"] = coordinates[0] if geometry["type"] == "Polygon" else coordinates


def _set_style(item: Dict[str, Any], kind: str, style: Mapping[str, Any]) -> None:
    if "color" in style:
        item["color" if kind == "point" else "stroke_color"] = style["color"]
    for name in ("line_width", "fill_color"):
        if name in style:
            item[name] = style[name]


def _set_details(item: Dict[str, Any], values: Mapping[str, Any]) -> None:
    item.update({name: values[name] for name in ("label", "description", "category", "fields", "observed_at", "source") if name in values})


class _Refused(ValueError):
    def __init__(self, field: str, code: str, message: str):
        super().__init__(message)
        self.field, self.code = field, code


def _find(payload: Dict[str, Any], feature_id: str, retracted: List[Dict[str, str]]) -> Tuple[Dict[str, Any], str]:
    for name, kind in SHAPES:
        for item in payload[name]:
            if item["feature_id"] == feature_id:
                return item, kind
    if any(item["id"] == feature_id for item in retracted):
        raise _Refused("feature_id", NOT_ACTIVE, "This feature was removed earlier in the list.")
    raise _Refused("feature_id", NOT_ON_MAP, "Feature not found.")


def _apply_one(payload: Dict[str, Any], operation: Mapping[str, Any], done: Dict[str, List[Dict[str, str]]]) -> None:
    kind_of_change = operation["type"]
    if kind_of_change == "add_feature":
        if sum(len(payload[name]) for name, _ in SHAPES) >= MAX_FEATURES:
            raise _Refused("", LIMIT, f"A map in an answer holds up to {MAX_FEATURES} features.")
        kind = _KIND_OF_GEOMETRY[operation["geometry"]["type"]]
        payload["feature_seq"] += 1
        feature_id = f"F-{payload['feature_seq']:04d}"
        item = {"id": feature_id, "feature_id": feature_id, "label": "", "description": ""}
        item.update({"color": DEFAULT_COLOR, "icon_name": ""} if kind == "point" else {"stroke_color": DEFAULT_COLOR})
        item.update({"line_width": 4} if kind == "path" else {"fill_color": DEFAULT_FILL} if kind == "area" else {})
        _set_geometry(item, operation["geometry"])
        _set_details(item, operation)
        _set_style(item, kind, operation.get("style") or {})
        payload[_LIST_OF_KIND[kind]].append(item)
        done["added"].append({"id": feature_id, "label": item["label"]})
    elif kind_of_change == "update_feature":
        item, kind = _find(payload, operation["feature_id"], done["retracted"])
        changes = operation["changes"]
        if "geometry" in changes:
            if _KIND_OF_GEOMETRY[changes["geometry"]["type"]] != kind:
                raise _Refused("geometry", INVALID_VALUE, "A feature can't change kind. Remove it and add a new one.")
            _set_geometry(item, changes["geometry"])
        if set(changes.get("style") or {}) - set(_STYLES[kind]):
            raise _Refused("style", INVALID_VALUE, f"A {kind} can't have that style.")
        _set_details(item, changes)
        _set_style(item, kind, changes.get("style") or {})
        if not any(entry["id"] == item["feature_id"] for entry in (*done["added"], *done["updated"])):
            done["updated"].append({"id": item["feature_id"], "label": item["label"]})
    elif kind_of_change == "retract_feature":
        item, kind = _find(payload, operation["feature_id"], done["retracted"])
        payload[_LIST_OF_KIND[kind]].remove(item)
        done["updated"] = [entry for entry in done["updated"] if entry["id"] != item["feature_id"]]
        done["retracted"].append({"id": item["feature_id"], "label": item["label"]})
    elif kind_of_change == "set_basemap":
        if operation["basemap"] not in INLINE_BASEMAPS:
            raise _Refused("basemap", NOT_AVAILABLE, f"The basemap must be {' or '.join(INLINE_BASEMAPS)}.")
        payload["tileset_id"] = operation["basemap"]
    else:
        raise _Refused("type", NOT_AVAILABLE, "A map in an answer has no phases, and its imagery layers can't be changed.")


def apply_operations(
    payload: Mapping[str, Any], operations: List[Dict[str, Any]],
) -> Tuple[Dict[str, Any], Dict[str, List[Dict[str, str]]], List[Dict[str, Any]]]:
    """The payload with checked operations applied, what they did, and a finding for each that can't be."""
    changed = editable_payload(payload)
    done: Dict[str, List[Dict[str, str]]] = {"added": [], "updated": [], "retracted": []}
    findings = []
    for index, operation in enumerate(operations):
        try:
            _apply_one(changed, operation, done)
        except _Refused as exc:
            findings.append(finding(index, operation["type"], exc.field, exc.code, str(exc)))
    if done["added"]:
        # The answer may have asked for a fixed view. A new place outside it would never be seen.
        changed["view"] = {**(changed.get("view") or {}), "fit_to_features": True}
    if not findings and not changed.get("layers") and not any(changed[name] for name, _ in SHAPES):
        findings.append(finding(None, "", "operations", LIMIT, "A map in an answer needs at least one feature or imagery layer left on it."))
    if not findings and len(json.dumps(changed)) > MAX_PAYLOAD_LENGTH:
        findings.append(finding(None, "", "operations", LIMIT, "The map would be too large to keep in an answer."))
    return changed, done, findings


def _with_basemap(template: Any, tileset_id: Any) -> Any:
    """The answer's own tile address, asking for another basemap. The token in it is left alone."""
    if not isinstance(template, str) or tileset_id not in INLINE_BASEMAPS:
        return template
    parts = urlsplit(template)
    query = [(name, tileset_id if name == "tilesetId" else value) for name, value in parse_qsl(parts.query, keep_blank_values=True)]
    # The {z}, {x} and {y} the map fills in have to stay as they are.
    return urlunsplit(parts._replace(query=urlencode(query, safe="{}")))


def with_version(citation: Mapping[str, Any], version: Mapping[str, Any]) -> Dict[str, Any]:
    """A citation showing a version of its map instead of the map it was made with."""
    result = map_result(citation)
    if result is None:
        return dict(citation)
    payload = {**copy.deepcopy(dict(version)), "tile_url_template": _with_basemap(
        result["map_payload"].get("tile_url_template"), version.get("tileset_id"),
    )}
    count = sum(len(payload.get(name) or []) for name, _ in SHAPES)
    return {**citation, "function_result": {
        **result, "map_payload": payload,
        "summary": f"An interactive map with {count} feature{'' if count == 1 else 's'}, edited after it was made.",
    }}


def use_kept_versions(payloads: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Artifact payloads by id, with each edited map showing its kept version and its records taken out."""
    records = {key: value for key, value in payloads.items() if value.get("artifact_kind") in (KIND_HISTORY, KIND_VERSION)}
    if not records:
        return payloads
    kept = {key: value for key, value in payloads.items() if key not in records}
    for history in records.values():
        original = kept.get(str(history.get("map_artifact_id") or "")) if history["artifact_kind"] == KIND_HISTORY else None
        version = records.get(str(history.get("current") or "")) if original else None
        if version and isinstance(version.get("map_payload"), dict) and isinstance(original.get("citation"), dict):
            kept[history["map_artifact_id"]] = {**original, "citation": with_version(original["citation"], version["map_payload"])}
    return kept
