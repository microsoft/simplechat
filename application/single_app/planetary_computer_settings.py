# planetary_computer_settings.py
"""The Planetary Computer action's configuration: its two catalogs, what an action may set, and who may run it.

This module imports nothing of the application or of Azure, so the action catalog, the loader and the
save routes can apply these rules without the client in ``functions_planetary_computer``.
"""

import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit


PLANETARY_COMPUTER_PLUGIN_TYPE = "planetary_computer"
PLANETARY_COMPUTER_DISPLAY_NAME = "Planetary Computer"

CATALOG_SOURCE_PUBLIC = "public_catalog"
CATALOG_SOURCE_GEOCATALOG = "geocatalog"
CATALOG_SOURCES = (CATALOG_SOURCE_PUBLIC, CATALOG_SOURCE_GEOCATALOG)

PUBLIC_CATALOG_ENDPOINT = "https://planetarycomputer.microsoft.com"

# A GeoCatalog's address ends in its cloud's suffix, which also decides the token it is given.
GEOCATALOG_TOKEN_SCOPES = {
    ".geocatalog.spatio.azure.com": "https://geocatalog.spatio.azure.com/.default",
    ".geocatalog.spatio.azure.us": "https://geocatalog.spatio.azure.us/.default",
}

MAX_SCENES = 50
MAX_ALLOWED_COLLECTIONS = 100
MAX_ALLOWED_PRESETS = 50

ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
PRESET_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}")
HOST_LABEL_PATTERN = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")

SWITCHED_OFF_MESSAGE = (
    "Planetary Computer actions are turned off. An admin can turn them on in Admin Settings > Actions."
)
GEOCATALOG_SCOPE_MESSAGE = (
    "Only a global action can read a GeoCatalog, because it reads with SimpleChat's own identity. "
    "Ask an admin to add it as a global action, or use the Planetary Computer data catalog."
)
# A map layer's source type, and the catalog an action of that kind reads.
CATALOG_OF_LAYER_SOURCE = {"planetary_computer": CATALOG_SOURCE_PUBLIC, "geocatalog": CATALOG_SOURCE_GEOCATALOG}


def _additional_fields(manifest: Any) -> Dict[str, Any]:
    fields = manifest.get("additionalFields") if isinstance(manifest, dict) else None
    return fields if isinstance(fields, dict) else {}


def get_catalog_source(manifest: Any) -> str:
    """The catalog an action reads. Anything but an exact ``geocatalog`` is the public catalog."""
    source = str(_additional_fields(manifest).get("catalog_source") or "").strip().lower()
    return source if source in CATALOG_SOURCES else CATALOG_SOURCE_PUBLIC


def is_map_raster_layers_enabled(settings: Optional[Dict[str, Any]]) -> bool:
    return (settings or {}).get("enable_map_raster_layers") is True


def is_map_compare_enabled(settings: Optional[Dict[str, Any]]) -> bool:
    """Whether two imagery layers can be compared. It is on unless an admin turned it off, and needs imagery layers."""
    return is_map_raster_layers_enabled(settings) and (settings or {}).get("enable_map_compare", True) is not False


def is_planetary_computer_enabled(settings: Optional[Dict[str, Any]]) -> bool:
    return (settings or {}).get("enable_planetary_computer_action") is True


def planetary_computer_run_refusal(manifest: Any, settings: Optional[Dict[str, Any]]) -> Optional[str]:
    """Why this action may not run now, or None. Actions of every other type are never refused."""
    action_type = manifest.get("type") if isinstance(manifest, dict) else None
    if not isinstance(action_type, str) or action_type.strip().lower() != PLANETARY_COMPUTER_PLUGIN_TYPE:
        return None
    return None if is_planetary_computer_enabled(settings) else SWITCHED_OFF_MESSAGE


def planetary_computer_scope_error(manifest: Any, scope: str) -> Optional[str]:
    """A GeoCatalog is read with SimpleChat's identity, so only an admin may point an action at one."""
    if get_catalog_source(manifest) == CATALOG_SOURCE_GEOCATALOG and scope != "global":
        return GEOCATALOG_SCOPE_MESSAGE
    return None


def normalize_geocatalog_endpoint(value: Any) -> str:
    """A GeoCatalog's address as ``https://host``, or ValueError.

    SimpleChat's token goes to this host, so only the documented GeoCatalog suffixes are accepted.
    """
    text = str(value or "").strip()
    message = (
        "Enter the GeoCatalog URI from its Azure resource, such as "
        "https://name.id.region.geocatalog.spatio.azure.com."
    )
    if not text or re.search(r"[\s\\]", text):
        raise ValueError(message)
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError as exc:
        raise ValueError(message) from exc
    host = (parts.hostname or "").lower()
    suffix = next((item for item in GEOCATALOG_TOKEN_SCOPES if host.endswith(item)), None)
    labels = host[:-len(suffix)].split(".") if suffix else []
    if (
        parts.scheme.lower() != "https" or not labels or port not in (None, 443)
        or parts.username is not None or parts.password is not None
        or parts.path not in ("", "/") or parts.query or parts.fragment
        or any(HOST_LABEL_PATTERN.fullmatch(label) is None for label in labels)
    ):
        raise ValueError(message)
    return f"https://{host}"


def _names(value: Any, pattern: "re.Pattern[str]", limit: int, label: str) -> List[str]:
    if value in (None, ""):
        return []
    items = re.split(r"[,\n]", value) if isinstance(value, str) else value
    if not isinstance(items, (list, tuple)):
        raise ValueError(f"{label} must be a list.")
    names = []
    for item in items:
        name = item.strip() if isinstance(item, str) else ""
        if isinstance(item, str) and not name:
            continue
        if pattern.fullmatch(name) is None:
            raise ValueError(f"{label} contains a value that is not a valid name.")
        if name not in names:
            names.append(name)
    if len(names) > limit:
        raise ValueError(f"{label} can hold at most {limit} entries.")
    return names


def normalize_allowed_collections(value: Any) -> List[str]:
    return _names(value, ID_PATTERN, MAX_ALLOWED_COLLECTIONS, "Allowed collections")


def normalize_allowed_presets(value: Any) -> List[str]:
    return _names(value, PRESET_PATTERN, MAX_ALLOWED_PRESETS, "Allowed render presets")


def normalize_scene_limit(value: Any) -> int:
    """The most scenes one search may return, from 1 to 50."""
    if value in (None, ""):
        return MAX_SCENES
    if isinstance(value, bool):
        raise ValueError(f"Scenes per search must be a whole number from 1 to {MAX_SCENES}.")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Scenes per search must be a whole number from 1 to {MAX_SCENES}.") from exc
    if not number.is_integer() or not 1 <= number <= MAX_SCENES:
        raise ValueError(f"Scenes per search must be a whole number from 1 to {MAX_SCENES}.")
    return int(number)


def apply_planetary_computer_defaults(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Set what the chosen catalog decides: the address and the sign-in.

    A value that cannot be used is left for ``planetary_computer_setting_errors`` to name.
    """
    fields = dict(_additional_fields(payload))
    source = get_catalog_source(payload)
    fields["catalog_source"] = source
    for name, normalize in (
        ("allowed_collections", normalize_allowed_collections),
        ("allowed_presets", normalize_allowed_presets),
        ("max_scenes_per_search", normalize_scene_limit),
    ):
        try:
            fields[name] = normalize(fields.get(name))
        except ValueError:
            continue
    if source == CATALOG_SOURCE_PUBLIC:
        payload["endpoint"] = PUBLIC_CATALOG_ENDPOINT
        payload["auth"] = {"type": "NoAuth"}
    else:
        try:
            payload["endpoint"] = normalize_geocatalog_endpoint(payload.get("endpoint"))
        except ValueError:
            payload["endpoint"] = str(payload.get("endpoint") or "").strip()
        payload["auth"] = {"type": "identity", "identity": "managed_identity"}
    payload.pop("identity_id", None)
    payload["additionalFields"] = fields
    return payload


def planetary_computer_setting_errors(manifest: Any) -> List[Tuple[str, str]]:
    """The settings to correct, as ``(message, setting path)``."""
    errors = []
    fields = _additional_fields(manifest)
    auth = manifest.get("auth") if isinstance(manifest.get("auth"), dict) else {}
    stated = fields.get("catalog_source")
    if stated not in (None, "") and stated not in CATALOG_SOURCES:
        errors.append(("Choose a catalog source.", "additionalFields.catalog_source"))
    if get_catalog_source(manifest) == CATALOG_SOURCE_GEOCATALOG:
        try:
            normalize_geocatalog_endpoint(manifest.get("endpoint"))
        except ValueError as exc:
            errors.append((str(exc), "endpoint"))
        if auth.get("type") != "identity":
            errors.append(("A GeoCatalog is read with SimpleChat's managed identity.", "auth.type"))
    else:
        if str(manifest.get("endpoint") or "").rstrip("/") != PUBLIC_CATALOG_ENDPOINT:
            errors.append((f"The public catalog's address is {PUBLIC_CATALOG_ENDPOINT}.", "endpoint"))
        if auth.get("type") != "NoAuth":
            errors.append(("The public catalog needs no sign-in.", "auth.type"))
    for name, normalize in (
        ("allowed_collections", normalize_allowed_collections),
        ("allowed_presets", normalize_allowed_presets),
        ("max_scenes_per_search", normalize_scene_limit),
    ):
        try:
            normalize(fields.get(name))
        except ValueError as exc:
            errors.append((str(exc), f"additionalFields.{name}"))
    return errors
