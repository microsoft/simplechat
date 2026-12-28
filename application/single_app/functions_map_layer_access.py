# functions_map_layer_access.py
"""Which of a map's layers a person may know about.

A layer drawn from an uploaded GeoTIFF is only for people who can open that file. For everyone else the map
says how many such layers it has and nothing more: no title, file, owner, dates or place. That holds wherever a
layer is named, so every reader of a map goes through here: the browser, an agent, Ask AI and an export.

The check is ``functions_raster_layers.may_read_layer_file``, the one a tile goes through. Other layers show to
anyone who can open the map: catalog imagery depends on the action that added it, which is the same for
everyone, and a data layer's features are part of the map.
"""

import json
import logging
from typing import Any, Dict, List, Mapping, Sequence, Tuple

from functions_appinsights import log_event
from map_layer_contract import SOURCE_UPLOADED_RASTER

MAP_RENDER_TYPE = "azure_maps_openlayers"
HIDDEN_COUNT = "hidden_layer_count"
CHANGE_LAYER_FIELDS = ("layers_added", "layers_updated", "layers_removed", "layers_reactivated")


def may_see_layer(layer: Any, user_id: str) -> bool:
    """Whether this person may know of a layer. No, when that can't be worked out."""
    source = layer.get("source") if isinstance(layer, Mapping) else None
    if not isinstance(source, Mapping) or source.get("type") != SOURCE_UPLOADED_RASTER:
        return True
    try:
        # Loaded only for a layer drawn from a file: the check brings the document and storage modules with it,
        # and every reader of a conversation comes through here, most with no map at all.
        from functions_raster_layers import may_read_layer_file

        return bool(user_id) and may_read_layer_file(source, user_id)
    except Exception as exc:
        log_event(
            "[MAP_LAYERS] Access to a layer's file could not be checked, so the layer is hidden.",
            extra={"error_type": type(exc).__name__}, level=logging.WARNING,
        )
        return False


def split_layers(layers: Any, user_id: str) -> Tuple[List[Any], int]:
    """The layers this person may see, and how many others there are."""
    held = layers if isinstance(layers, list) else []
    shown = [layer for layer in held if may_see_layer(layer, user_id)]
    return shown, len(held) - len(shown)


def without_hidden_layers(drawn: Dict[str, Any], user_id: str) -> Dict[str, Any]:
    """A drawn map, from a snapshot or an answer, as this person may see it. The one given is not changed."""
    # A count is only ever one made here for this person.
    checked = {name: value for name, value in drawn.items() if name != HIDDEN_COUNT}
    shown, hidden = split_layers(drawn.get("layers"), user_id)
    if not hidden:
        return checked
    checked.update({"layers": shown, HIDDEN_COUNT: hidden})
    if not any(drawn.get(kind) for kind in ("markers", "paths", "areas")):
        # With no places of its own a map opens on its layers, so where it opens says where they are.
        checked.pop("view", None)
    compared = drawn.get("compare")
    if isinstance(compared, Mapping) and not {compared.get("left"), compared.get("right")} <= {layer.get("id") for layer in shown}:
        checked.pop("compare")
    return checked


def hide_layers_in_result(result: Any, user_id: str) -> Any:
    """An action's result, with the map it drew as this person may see it. Anything else is returned as it is."""
    parsed = result
    if isinstance(result, str):
        # Most results are not maps, and some are large, so only a likely one is parsed.
        if MAP_RENDER_TYPE not in result or SOURCE_UPLOADED_RASTER not in result:
            return result
        try:
            parsed = json.loads(result)
        except ValueError:
            return result
    if not isinstance(parsed, dict) or parsed.get("render_type") != MAP_RENDER_TYPE:
        return result
    drawn = parsed.get("map_payload")
    if not isinstance(drawn, dict) or not drawn.get("layers"):
        return result
    checked = {**parsed, "map_payload": without_hidden_layers(drawn, user_id)}
    return json.dumps(checked, ensure_ascii=False) if isinstance(result, str) else checked


def hide_layers_in_messages(messages: Any, user_id: str) -> Any:
    """Messages whose maps are as this person may see them, for a model or an export."""
    if not isinstance(messages, list):
        return messages
    return [
        {**message, "agent_citations": [
            {**citation, "function_result": hide_layers_in_result(citation["function_result"], user_id)}
            if isinstance(citation, dict) and "function_result" in citation else citation
            for citation in message["agent_citations"]
        ]}
        if isinstance(message, dict) and isinstance(message.get("agent_citations"), list) else message
        for message in messages
    ]


# --- What was done to a map -----------------------------------------------------------------------


def _layer_ids(change: Mapping[str, Any]) -> List[str]:
    entries = [entry for name in CHANGE_LAYER_FIELDS for entry in change.get(name) or []]
    return [entry.get("id") if isinstance(entry, Mapping) else entry for entry in entries]


def _seen_ids(client: Any, actor: Any, map_id: str) -> set:
    """Every layer the map has or had that this person may see. An older map server lists only the ones it has."""
    held = (client.list_layers(actor, map_id, include_removed=True) or {}).get("items") or []
    return {layer["id"] for layer in held if may_see_layer(layer, actor.user_id)}


def visible_changes(client: Any, actor: Any, map_id: str, changes: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Changes to a map, without the names and the note of one that touched a layer this person may not see."""
    if not any(_layer_ids(change) for change in changes):
        return list(changes)
    seen = _seen_ids(client, actor, map_id)
    return [
        change if seen.issuperset(_layer_ids(change)) else {**change, "labels": [], "note": ""}
        for change in changes
    ]


def visible_rewind(client: Any, actor: Any, map_id: str, result: Dict[str, Any]) -> Dict[str, Any]:
    """The answer to a restore or an undo, without the name of a layer it left alone that this person may not see."""
    refused = result.get("refused") or []
    if not any(item.get("kind") == "layer" for item in refused):
        return result
    seen = _seen_ids(client, actor, map_id)
    return {**result, "refused": [
        {**item, "label": "Layer"} if item.get("kind") == "layer" and item.get("id") not in seen else item for item in refused
    ]}
