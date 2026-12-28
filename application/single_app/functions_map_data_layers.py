# functions_map_data_layers.py
"""Data layers: the features of a map file, drawn on a map as they are in the file.

A map keeps a record of the file and of how to draw it (``map_layer_contract``), never the features. They stay
in the file's own store (``functions_geospatial_store``) and go from there to the browser, so they never pass
through a model. The file is one uploaded to a workspace, or one an action saved in a conversation from what it
computed (``functions_saved_map_files``).

The person who adds a layer must be able to read the file at that moment. After that, whoever can open the map
sees the layer, as they see its other features. The browser asks with the token ``functions_map_layer_tokens``
made for that person after their access to the map was checked. A file that was deleted, or that content
screening holds, is not served to anyone.

A log record names the outcome and counts. It never holds a token, a place, a file or a property.
"""

import math
import threading
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from azure.cosmos.exceptions import CosmosResourceNotFoundError

from config import cosmos_group_documents_container, cosmos_public_documents_container, cosmos_user_documents_container
from content_screening.contracts import ScreeningError
from functions_geospatial_features import open_document_store, open_feature_context
from functions_geospatial_operations import GeospatialInputError
from functions_map_layer_tokens import LayerTileError, read_layer_tile_token
from functions_saved_map_files import open_saved_file, open_saved_file_on_map
from geospatial_settings import DATA_LAYERS_OFF_MESSAGE, is_map_data_layers_enabled
from map_layer_contract import (
    LAYER_TITLE_MAX,
    SOURCE_GENERATED_VECTOR,
    SOURCE_UPLOADED_VECTOR,
    VECTOR_KIND,
    normalize_layer,
    normalize_layer_changes,
)
from map_layer_styles import find_property, resolve_style


# What one answer may hold. Past any of these the browser is told to zoom in, and nothing is thinned.
MAX_FEATURES = 5_000
MAX_VERTICES = 200_000
MAX_BYTES = 16 * 1024 * 1024
MAX_PROPERTIES = 40
MAX_VALUE_CHARACTERS = 500
MAX_CONCURRENT_READS = 4
READ_WAIT_SECONDS = 10
# A file with one point has no width. This is about 50 meters.
LEAST_SPAN_DEGREES = 0.0005

_READS = threading.BoundedSemaphore(MAX_CONCURRENT_READS)


# --- Making a layer -------------------------------------------------------------------------------


def _open_file(document_id: Any, file_id: Any, user_id: str, conversation_id: str) -> Tuple[Any, str, Dict[str, Any]]:
    """The file's store, what to call it, and the layer source that names it, for a person who can open it."""
    document, saved = str(document_id or "").strip(), str(file_id or "").strip()
    if bool(document) == bool(saved):
        raise ValueError("Give either the document_id of an uploaded map file or the file_id of a saved GeoJSON file.")
    try:
        if saved:
            store, name = open_saved_file(saved, user_id, conversation_id)
            return store, name, {"type": SOURCE_GENERATED_VECTOR, "conversation_id": conversation_id, "file_id": saved}
        store, name, scope = open_feature_context(document, user_id, conversation_id=conversation_id or None)
        return store, name, {"type": SOURCE_UPLOADED_VECTOR, "document_id": document, "document_scope": scope}
    except ScreeningError as exc:
        raise GeospatialInputError(exc.public_message, error_type=exc.code) from exc


def _layer_number(store: Any, name: Any) -> int:
    if name in (None, ""):
        if len(store.layers) == 1:
            return 0
        listed = ", ".join(layer["name"] or layer["key"] for layer in store.layers[:50])
        raise ValueError(f"The file has {len(store.layers)} layers. Name one: {listed}.")
    number = store.layer_number(str(name))
    if number is None:
        listed = ", ".join(layer["name"] or layer["key"] for layer in store.layers[:50])
        raise ValueError(f"The file has no layer named {name}. It has: {listed}.")
    return number


def _drawn_numbers(store: Any, number: int) -> np.ndarray:
    """The layer's features that have a place. A record with none is in the file and can't be drawn."""
    located = store.located_numbers()
    return located[store.layer_numbers[located] == number]


def _drawable_bounds(box: Sequence[float]) -> List[float]:
    """The layer's extent, given some width and height where it has none."""
    sides = []
    for low, high, limit in ((box[0], box[2], 180), (box[1], box[3], 90)):
        if high - low < LEAST_SPAN_DEGREES:
            middle = max(-limit + LEAST_SPAN_DEGREES, min(limit - LEAST_SPAN_DEGREES, (low + high) / 2))
            low, high = middle - LEAST_SPAN_DEGREES, middle + LEAST_SPAN_DEGREES
        sides.append((max(-limit, low), min(limit, high)))
    return [sides[0][0], sides[1][0], sides[0][1], sides[1][1]]


def _label(value: Any, store: Any) -> Optional[str]:
    return None if value in (None, "") else find_property(store.properties, value)["name"]


def build_document_layer(
    user_id: str, document_id: Any, settings: Dict[str, Any], *,
    file_id: Any = "", layer: Any = "", title: Any = "", style: Any = None, label_property: Any = "",
    conversation_id: str = "",
) -> Dict[str, Any]:
    """A contract layer for one layer of a map file this person can read. Raises ValueError, safe to show.

    ``document_id`` is an uploaded file. ``file_id`` is one an action saved in ``conversation_id``.
    """
    if not is_map_data_layers_enabled(settings):
        raise ValueError(DATA_LAYERS_OFF_MESSAGE)
    store, file_name, source = _open_file(document_id, file_id, user_id, conversation_id)
    number = _layer_number(store, layer)
    held = store.layers[number]
    if held["bounds"] is None:
        raise ValueError("No feature in that layer has a place, so there is nothing to draw.")
    members = _drawn_numbers(store, number)
    return normalize_layer({
        "kind": VECTOR_KIND,
        "title": str(title or "").strip() or (held["name"] or file_name or "Data layer")[:LAYER_TITLE_MAX],
        "source": {**source, "layer_key": held["key"]},
        "bounds": _drawable_bounds(held["bounds"]),
        "feature_count": len(members),
        "vertex_count": int(store.vertices[members].sum()),
        "style": resolve_style(style, store.properties),
        "label_property": _label(label_property, store),
    })


def resolve_layer_changes(
    layer: Dict[str, Any], changes: Dict[str, Any], user_id: str, *, conversation_id: str = "",
) -> Dict[str, Any]:
    """Changes to a data layer in their stored form. New colors or labels are checked against the file."""
    if not {"style", "label_property"} & set(changes):
        return normalize_layer_changes(changes, VECTOR_KIND)
    source = layer["source"]
    # A saved file is in the conversation it was made in, wherever the map is open now.
    store, _file_name, _source = _open_file(
        source.get("document_id"), source.get("file_id"), user_id, source.get("conversation_id") or conversation_id,
    )
    resolved = dict(changes)
    if "style" in changes:
        resolved["style"] = resolve_style(changes["style"], store.properties)
    if "label_property" in changes:
        resolved["label_property"] = _label(changes["label_property"], store)
    return normalize_layer_changes(resolved, VECTOR_KIND)


# --- Serving its features -------------------------------------------------------------------------


_CONTAINERS = {
    "personal": lambda: cosmos_user_documents_container,
    "group": lambda: cosmos_group_documents_container,
    "public": lambda: cosmos_public_documents_container,
}


def _open_layer(source: Dict[str, Any], user_id: str) -> Tuple[Any, int]:
    """The store behind a layer, with the file's state checked now. The map vouches for the person, not the file."""
    gone = LayerTileError(404, "layer_unavailable", "The file behind this layer is no longer available.")
    try:
        if source["type"] == SOURCE_GENERATED_VECTOR:
            store, _file_name = open_saved_file_on_map(source["file_id"], source["conversation_id"])
        else:
            document_id = source["document_id"]
            document = _CONTAINERS[source["document_scope"]]().read_item(item=document_id, partition_key=document_id)
            store, _file_name = open_document_store(document, user_id, resolver=lambda *_arguments: document)
    except (CosmosResourceNotFoundError, ScreeningError, GeospatialInputError, LookupError, PermissionError) as exc:
        raise gone from exc
    number = store.layer_number(source["layer_key"])
    if number is None:
        raise gone
    return store, number


def parse_box(value: Any) -> Optional[List[float]]:
    """``west,south,east,north`` in degrees, or None when none was given."""
    if value in (None, ""):
        return None
    parts = str(value).split(",") if len(str(value)) <= 200 else []
    try:
        box = [float(part) for part in parts]
    except ValueError:
        box = []
    if len(box) != 4 or not all(math.isfinite(side) for side in box) or box[0] >= box[2] or box[1] >= box[3]:
        raise LayerTileError(400, "invalid_box", "bbox must be west,south,east,north.")
    return box


def _shown_value(value: Any) -> Any:
    if isinstance(value, str) and len(value) > MAX_VALUE_CHARACTERS:
        return value[:MAX_VALUE_CHARACTERS] + "..."
    if isinstance(value, (list, dict)):
        text = str(value)
        return text if len(text) <= MAX_VALUE_CHARACTERS else text[:MAX_VALUE_CHARACTERS] + "..."
    return value


def _shown_feature(number: int, feature: Dict[str, Any], needed: Sequence[str]) -> Dict[str, Any]:
    held = feature.get("properties") or {}
    # The property the layer is colored or labeled by is always sent, wherever it comes in the file.
    names = list(dict.fromkeys([*(name for name in needed if name in held), *held]))
    shown = {
        "type": "Feature", "id": number, "geometry": feature["geometry"],
        "properties": {name: _shown_value(held[name]) for name in names[:MAX_PROPERTIES]},
    }
    if len(names) > MAX_PROPERTIES:
        shown["properties_left_out"] = len(names) - MAX_PROPERTIES
    return shown


def _fits(store: Any, numbers: np.ndarray) -> bool:
    return (
        len(numbers) <= MAX_FEATURES
        and int(store.vertices[numbers].sum()) <= MAX_VERTICES
        and int(store.lengths[numbers].sum()) <= MAX_BYTES
    )


def layer_features(token: Any, user_id: str, settings: Dict[str, Any], box: Optional[List[float]]) -> Dict[str, Any]:
    """The features of a data layer to draw: all of them when they fit one answer, otherwise those near ``box``.

    ``complete`` says the whole layer is here, so there is nothing more to ask for. When even the box holds too
    much the answer has no features, and ``reason`` says whether zooming in would help.
    """
    if not is_map_data_layers_enabled(settings):
        raise LayerTileError(404, "layers_off", "Data layers are turned off.")
    allowed = read_layer_tile_token(token, user_id)
    if allowed["kind"] != VECTOR_KIND:
        raise LayerTileError(400, "invalid_layer", "That layer has no features.")
    if not _READS.acquire(timeout=READ_WAIT_SECONDS):
        raise LayerTileError(503, "layers_busy", "Too many layers are loading. Try again shortly.", retry_after=5)
    try:
        store, number = _open_layer(allowed["source"], user_id)
        numbers = _drawn_numbers(store, number)
        answer = {"type": "FeatureCollection", "complete": True, "features": []}
        if not _fits(store, numbers):
            answer["complete"] = False
            if box is None:
                return {**answer, "reason": "too_many"}
            near = store.numbers_near([box])
            numbers = near[store.layer_numbers[near] == number]
            if not _fits(store, numbers):
                # One shape that is too large on its own stays too large at every zoom.
                alone = store.vertices[numbers].max() > MAX_VERTICES or store.lengths[numbers].max() > MAX_BYTES
                return {**answer, "reason": "too_detailed" if alone else "too_many"}
        answer["features"] = [
            _shown_feature(position, feature, allowed["properties"])
            for batch in store.features(numbers) for position, feature in batch
        ]
        return answer
    finally:
        _READS.release()
