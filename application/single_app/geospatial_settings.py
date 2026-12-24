# geospatial_settings.py
"""The Geospatial action's configuration: its switch, its limit and what a saved action holds.

This module imports nothing of the application, so the action catalog, the loader and the save routes
can apply these rules without loading the geometry libraries in ``functions_geospatial_operations``.
"""

from typing import Any, Dict, List, Optional, Tuple


GEOSPATIAL_PLUGIN_TYPE = "geospatial"
GEOSPATIAL_DISPLAY_NAME = "Geospatial"
# A marker the action manifest requires. The action calls no server.
GEOSPATIAL_DEFAULT_ENDPOINT = "internal://geospatial"

DEFAULT_MAX_VERTICES = 20_000
MIN_VERTEX_LIMIT = 100
MAX_VERTEX_LIMIT = 100_000
MAX_RETURNED_FEATURES = 500

DATA_LAYERS_OFF_MESSAGE = "Data layers on maps are turned off. An admin can turn them on in Admin Settings > Actions."
GEOSPATIAL_SWITCHED_OFF_MESSAGE = "Geospatial actions are turned off. An admin can turn them on in Admin Settings > Actions."


def is_geospatial_enabled(settings: Optional[Dict[str, Any]]) -> bool:
    return (settings or {}).get("enable_geospatial_action") is True


def is_map_data_layers_enabled(settings: Optional[Dict[str, Any]]) -> bool:
    """Whether maps draw the features of uploaded map files."""
    return (settings or {}).get("enable_map_data_layers") is True


def offers_map_data_layers(settings: Optional[Dict[str, Any]]) -> bool:
    """Whether an agent can add one. A file's features are kept only while Enhanced Citations is on."""
    return is_map_data_layers_enabled(settings) and (settings or {}).get("enable_enhanced_citations") is True


def geospatial_run_refusal(manifest: Any, settings: Optional[Dict[str, Any]]) -> Optional[str]:
    """Why this action may not run now, or None. Actions of every other type are never refused."""
    action_type = manifest.get("type") if isinstance(manifest, dict) else None
    if not isinstance(action_type, str) or action_type.strip().lower() != GEOSPATIAL_PLUGIN_TYPE:
        return None
    return None if is_geospatial_enabled(settings) else GEOSPATIAL_SWITCHED_OFF_MESSAGE


def normalize_vertex_limit(value: Any) -> int:
    """The most positions one geometry passed to the action may have."""
    if value in (None, ""):
        return DEFAULT_MAX_VERTICES
    message = f"Most vertices per geometry must be a whole number from {MIN_VERTEX_LIMIT} to {MAX_VERTEX_LIMIT}."
    if isinstance(value, bool):
        raise ValueError(message)
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(message) from exc
    if not number.is_integer() or not MIN_VERTEX_LIMIT <= number <= MAX_VERTEX_LIMIT:
        raise ValueError(message)
    return int(number)


def normalize_feature_limit(value: Any) -> int:
    """The most features one call may return, from 1 to 500."""
    if value in (None, ""):
        return MAX_RETURNED_FEATURES
    message = f"Most features per answer must be a whole number from 1 to {MAX_RETURNED_FEATURES}."
    if isinstance(value, bool):
        raise ValueError(message)
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(message) from exc
    if not number.is_integer() or not 1 <= number <= MAX_RETURNED_FEATURES:
        raise ValueError(message)
    return int(number)


def apply_geospatial_defaults(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Set the address and sign-in every Geospatial action has. There is nothing else to configure."""
    payload["endpoint"] = GEOSPATIAL_DEFAULT_ENDPOINT
    payload["auth"] = {"type": "NoAuth"}
    payload.pop("identity_id", None)
    return payload


def geospatial_setting_errors(manifest: Any) -> List[Tuple[str, str]]:
    """The settings to correct, as ``(message, setting path)``."""
    manifest = manifest if isinstance(manifest, dict) else {}
    auth = manifest.get("auth") if isinstance(manifest.get("auth"), dict) else {}
    errors = []
    if manifest.get("endpoint") != GEOSPATIAL_DEFAULT_ENDPOINT:
        errors.append(("A Geospatial action has no address to set.", "endpoint"))
    if auth.get("type") != "NoAuth":
        errors.append(("A Geospatial action needs no sign-in.", "auth.type"))
    return errors
