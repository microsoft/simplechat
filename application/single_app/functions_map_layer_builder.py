# functions_map_layer_builder.py
"""Makes a map layer from scenes in an imagery catalog, or an uploaded GeoTIFF. The one place a layer is made.

An imagery action answers with a *reference*: which action, which scenes and which view. An agent passes it
to a map action, and the layer is built again here from what the catalog says, after checking that the
person may use the imagery action. So a layer's dates, bounds, legend and source never come from a model,
and a reference that was made up gets no further than one the person could have asked for.

An uploaded GeoTIFF is named by its document id instead (``functions_raster_layers``).
"""

import json
import math
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from functions_action_catalog import _action_ref, resolve_action_manifest
from functions_action_manifest import get_action_origin
from functions_planetary_computer import CatalogClient, CatalogError, list_presets, require_id
from functions_raster_layers import is_raster_reference, raster_layer
from map_layer_contract import ATTRIBUTION_MAX, MAX_MOSAIC_ITEMS, normalize_layer
from planetary_computer_settings import (
    CATALOG_OF_LAYER_SOURCE,
    PLANETARY_COMPUTER_PLUGIN_TYPE,
    get_catalog_source,
    is_map_raster_layers_enabled,
    normalize_allowed_collections,
    normalize_allowed_presets,
    planetary_computer_run_refusal,
)


REFERENCE_FIELDS = ("action_ref", "collection_id", "item_ids", "render", "title")
LAYERS_OFF_MESSAGE = "Imagery layers on maps are turned off. An admin can turn them on in Admin Settings."
UNAVAILABLE_MESSAGE = "The imagery action in this layer isn't available to you."

# Below this a scene is a few pixels, and every tile would still be read from the catalog.
LAYER_MIN_ZOOM = 6
LAYER_DEFAULT_MAX_ZOOM = 14
LAYER_MAX_ZOOM_RANGE = (8, 20)
METRES_PER_PIXEL_AT_ZOOM_0 = 156543.03


def _parse(value: Any, name: str, kinds: Tuple[type, ...]) -> Any:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as exc:
            raise ValueError(f"{name} must be valid JSON.") from exc
    if not isinstance(value, kinds):
        raise ValueError(f"{name} must be a JSON {' or '.join({'dict': 'object', 'list': 'array'}[kind.__name__] for kind in kinds)}.")
    return value


def parse_item_ids(value: Any) -> List[str]:
    """1 to 10 different scene ids, from a list or its JSON. One bare id is taken as a list of one."""
    if isinstance(value, str) and value.strip() and value.strip()[0] not in "[{\"":
        value = [value.strip()]
    items = _parse(value, "item_ids", (list,))
    if not 1 <= len(items) <= MAX_MOSAIC_ITEMS:
        raise ValueError(f"item_ids must list 1 to {MAX_MOSAIC_ITEMS} scenes.")
    checked = [require_id(item, "item_ids") for item in items]
    if len(set(checked)) != len(checked):
        raise ValueError("item_ids names a scene twice.")
    return checked


def action_identity(manifest: Dict[str, Any]) -> Tuple[str, str, str]:
    """An action's scope, that scope's id and its own id, as the application loaded it."""
    origin = get_action_origin(manifest)
    if origin is not None:
        return origin.scope_type, origin.scope_id or "global", origin.action_id
    action_id = str(manifest.get("id") or "")
    scope = str(manifest.get("scope") or "").lower()
    if scope == "group" or manifest.get("is_group"):
        return "group", str(manifest.get("group_id") or ""), action_id
    if scope != "global" and not manifest.get("is_global") and manifest.get("user_id"):
        return "personal", str(manifest["user_id"]), action_id
    return "global", "global", action_id


def _day(moment: str) -> str:
    parsed = datetime.fromisoformat(moment.replace("Z", "+00:00"))
    return f"{parsed.day} {parsed:%b %Y}"


def _dates(scenes: List[Dict[str, Any]]) -> Dict[str, str]:
    """One scene's own date, or the range several cover. None when any scene is undated."""
    if len(scenes) == 1:
        scene = scenes[0]
        names = ("acquired_at",) if scene.get("acquired_at") else ("acquired_from", "acquired_to")
        return {name: scene[name] for name in names} if all(scene.get(name) for name in names) else {}
    starts = [scene.get("acquired_at") or scene.get("acquired_from") for scene in scenes]
    ends = [scene.get("acquired_at") or scene.get("acquired_to") for scene in scenes]
    if not all(starts) or not all(ends):
        return {}
    return {"acquired_from": min(starts), "acquired_to": max(ends)}


def _bounds(scenes: List[Dict[str, Any]]) -> List[float]:
    boxes = [scene.get("bbox") for scene in scenes]
    if not all(boxes):
        raise ValueError("The catalog gives no bounds for this scene, so it can't be drawn on a map.")
    if any(box[0] >= box[2] for box in boxes):
        raise ValueError("Imagery that crosses the 180° line can't be drawn on a map yet.")
    west, south, east, north = zip(*boxes)
    return [min(west), min(south), max(east), max(north)]


def _max_zoom(collection: Dict[str, Any]) -> int:
    """The zoom at which one pixel of the map is about one pixel of the picture."""
    sizes = collection.get("resolutions_m") or [
        asset["resolution_m"] for asset in collection.get("assets", []) if asset.get("resolution_m")
    ]
    sizes = [size for size in sizes if size > 0]
    if not sizes:
        return LAYER_DEFAULT_MAX_ZOOM
    low, high = LAYER_MAX_ZOOM_RANGE
    return max(low, min(high, math.ceil(math.log2(METRES_PER_PIXEL_AT_ZOOM_0 / min(sizes)))))


def _attribution(collection: Dict[str, Any], collection_id: str) -> str:
    text = str(collection.get("title") or collection_id)[:ATTRIBUTION_MAX]
    for index, provider in enumerate(collection.get("providers", [])):
        longer = f"{text}{', ' if index else ': '}{provider}"
        if len(longer) > ATTRIBUTION_MAX:
            break
        text = longer
    return text


def _preset(client: CatalogClient, collection_id: str, render: Any, allowed: List[str]) -> Dict[str, Any]:
    try:
        published = client.published_views(collection_id)
    except CatalogError as exc:
        if exc.error_type != "not_found":
            raise
        published = []
    offered = list_presets(client.source, collection_id, published, allowed)
    name = str(render or "").strip()
    chosen = next((preset for preset in offered if preset["preset"] == name), None)
    if chosen is None:
        names = ", ".join(preset["preset"] for preset in offered)
        raise ValueError(f"render must be one of {names}." if names else "This collection has no view that can be drawn on a map.")
    return chosen


def build_layer(
    manifest: Dict[str, Any], collection_id: Any, item_ids: Any, render: Any, title: Any = "",
    *, client: Optional[CatalogClient] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """A contract layer for these scenes, and the preset it is drawn with.

    ``manifest`` is an imagery action the person may use. Raises ValueError or CatalogError, both with
    messages that are safe to show.
    """
    collection_id = require_id(collection_id, "collection_id")
    items = parse_item_ids(item_ids)
    fields = manifest.get("additionalFields") if isinstance(manifest.get("additionalFields"), dict) else {}
    allowed = normalize_allowed_collections(fields.get("allowed_collections"))
    if allowed and collection_id not in allowed:
        raise ValueError(f"This action reads only these collections: {', '.join(allowed)}.")
    client = client or CatalogClient(manifest)
    preset = _preset(client, collection_id, render, normalize_allowed_presets(fields.get("allowed_presets")))
    collection = client.collection(collection_id)
    scenes = client.scenes_by_id(collection_id, items)
    dates = _dates(scenes)
    scope, scope_id, action_id = action_identity(manifest)
    catalog = get_catalog_source(manifest)
    source = {
        "type": next(kind for kind, name in CATALOG_OF_LAYER_SOURCE.items() if name == catalog),
        "action_id": action_id,
        "action_scope": scope,
        **({} if scope == "global" else {"action_owner_id": scope_id}),
        "collection": collection_id,
        **({"item": items[0]} if len(items) == 1 else {"items": items}),
        "render": preset["preset"],
    }
    if not str(title or "").strip():
        days = list(dict.fromkeys(_day(moment) for moment in dates.values()))
        title = ", ".join([str(collection.get("title") or collection_id)[:80], preset["preset"].replace("_", " "), " to ".join(days)])
        title = title.rstrip(", ")
    layer = normalize_layer({
        "title": str(title),
        "source": source,
        **dates,
        "bounds": _bounds(scenes),
        "min_zoom": LAYER_MIN_ZOOM,
        "max_zoom": _max_zoom(collection),
        "attribution": _attribution(collection, collection_id),
        "legend": preset["legend"] if (preset["legend"] or {}).get("type") in ("ramp", "classes") else None,
    })
    return layer, preset


def layer_reference(manifest: Dict[str, Any], layer: Dict[str, Any]) -> Dict[str, Any]:
    """What an agent passes to a map action to add this layer."""
    source = layer["source"]
    return {
        "action_ref": _action_ref(*action_identity(manifest)),
        "collection_id": source["collection"],
        "item_ids": source.get("items") or [source["item"]],
        "render": source["render"],
        "title": layer["title"],
    }


def layer_from_reference(
    user_id: str, reference: Any, settings: Dict[str, Any], *, client_factory: Any = CatalogClient,
) -> Dict[str, Any]:
    """Build the layer a reference names, when this person may use the action in it."""
    if not is_map_raster_layers_enabled(settings):
        raise ValueError(LAYERS_OFF_MESSAGE)
    reference = _parse(reference, "layer_json", (dict,))
    if is_raster_reference(reference):
        return raster_layer(user_id, reference, settings)
    unknown = [str(name)[:40] for name in reference if name not in REFERENCE_FIELDS]
    if unknown or any(not reference.get(name) for name in REFERENCE_FIELDS[:4]):
        raise ValueError(
            "layer_json must be the layer that an imagery action's prepare_map_layer returned, unchanged except for its "
            "title, or the document_id of an uploaded GeoTIFF."
        )
    try:
        manifest = resolve_action_manifest(user_id, reference["action_ref"], settings=settings)
    except (PermissionError, LookupError, ValueError) as exc:
        raise ValueError(UNAVAILABLE_MESSAGE) from exc
    if (
        manifest.get("type") != PLANETARY_COMPUTER_PLUGIN_TYPE
        or manifest.get("is_enabled", True) is not True
        or planetary_computer_run_refusal(manifest, settings)
    ):
        raise ValueError(UNAVAILABLE_MESSAGE)
    layer, _preset_used = build_layer(
        manifest, reference["collection_id"], reference["item_ids"], reference["render"], reference.get("title"),
        client=client_factory(manifest),
    )
    return layer


def layers_from_references(
    user_id: str, layers_json: Any, settings: Dict[str, Any], *, maximum: int, client_factory: Any = CatalogClient,
) -> List[Dict[str, Any]]:
    """The layers for one map, from the bottom one up. An empty list when none was given."""
    if layers_json in (None, "", "[]", []):
        return []
    references = _parse(layers_json, "layers_json", (list, dict))
    references = [references] if isinstance(references, dict) else references
    if len(references) > maximum:
        raise ValueError(f"A map holds up to {maximum} imagery layers.")
    return [
        {**layer_from_reference(user_id, reference, settings, client_factory=client_factory), "id": f"L-{index:04d}", "order": index}
        for index, reference in enumerate(references, start=1)
    ]
