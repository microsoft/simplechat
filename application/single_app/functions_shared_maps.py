# functions_shared_maps.py
"""SimpleChat's side of the shared map server: its settings, who a call acts for, and the HTTP client.

The Azure Maps action has two map sources. ``azure_maps`` calls Azure Maps directly with the action's
key and returns a self-contained map per message. ``shared_map_server`` keeps one persistent map per
piece of work on SimpleChat's shared map server (``application/external_apps/map_server``), which
agents add to in phases.

SimpleChat owns users, groups and conversations, so it decides who a map call acts for and sends that
as the actor context. The map server trusts the context only from a caller holding its app role, which
SimpleChat proves with its managed identity. The scope follows the conversation: a group collaboration
conversation acts in its group, anything else in the person's own scope.
"""

import base64
import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple
from urllib.parse import quote

import requests
from azure.cosmos.exceptions import CosmosResourceNotFoundError
from azure.identity import DefaultAzureCredential

from config import cosmos_conversations_container
from functions_appinsights import log_event
from functions_collaboration import (
    build_conversation_participation_context,
    get_collaboration_conversation_for_source,
    is_group_collaboration_conversation,
)
from functions_group import find_group_by_id, get_user_role_in_group
from functions_settings import get_settings
from map_layer_contract import (
    LAYER_ID_PATTERN,
    SOURCE_UPLOADED_RASTER,
    LayerContractError,
    normalize_layer,
    normalize_layer_changes,
)
from map_operations import normalize_operations
from shared_map_settings import normalize_map_server_audience, normalize_map_server_url


SHARED_MAP_CHANGE_RENDER_TYPE = "shared_map_change"
SHARED_MAP_TILE_ROUTE_PREFIX = "/api/shared-maps/tiles"

# How a person reached a map. The map server refuses every write that comes through a share or a job.
VIA_CONVERSATION = "conversation"
VIA_DOCUMENT = "document"
VIA_SHARE = "share"
VIA_SYSTEM = "system"
# The first map server that knows ``via``, archives a map and can list every map. An older one refuses
# an actor field it doesn't know, so anything but the conversation path is held back from it.
ARTIFACT_SERVER_VERSION = (0, 3, 0)
LAYER_SERVER_VERSION = (0, 4, 0)
# From here a map also holds data layers, which draw the features of an uploaded file.
DATA_LAYER_SERVER_VERSION = (0, 11, 0)
# The first map server that keeps a data layer of a file saved in a conversation.
SAVED_FILE_LAYER_SERVER_VERSION = (0, 14, 0)
# The first map server that applies a list of operations as one change.
OPERATIONS_SERVER_VERSION = (0, 5, 0)
# The first map server that can restore a version and undo a change.
RESTORE_SERVER_VERSION = (0, 6, 0)
# The first map server that knows a request sent again, and reads features by id.
ASK_AI_SERVER_VERSION = (0, 8, 0)
# The first map server that writes a map as a file.
# The first to count the layers a file leaves out. Earlier ones wrote each name into it, hidden or not.
EXPORT_SERVER_VERSION = (0, 13, 0)
EXPORT_MEDIA_TYPES = {"geojson": "application/geo+json", "kml": "application/vnd.google-earth.kml+xml"}
EXPORT_FILE_NAME_PATTERN = re.compile(r'filename="([A-Za-z0-9-]{1,80})\.(?:geojson|kml)"')
# The first map server that keeps layers from uploaded rasters.
UPLOADED_RASTER_SERVER_VERSION = (0, 12, 0)
SERVER_VERSION_CACHE_SECONDS = 300
SERVER_VERSION_RETRY_SECONDS = 30

ACTOR_HEADER = "X-Map-Actor"
# The roles that can add content to a group workspace can also add to the group's maps.
GROUP_WRITE_ROLES = ("Owner", "Admin", "DocumentManager")
# Fewer roles can put a group's map back to an earlier version or undo a change to it.
GROUP_RESTORE_ROLES = ("Owner", "Admin")
REQUEST_TIMEOUT_SECONDS = (5, 30)
EVENT_STREAM_TIMEOUT_SECONDS = (5, 60)
# The map server's location lookups, each a POST to /v1/<name>.
LOOKUP_OPERATIONS = frozenset({"geocode", "reverse-geocode", "search", "route", "reachable-area", "timezone"})
TOKEN_REFRESH_MARGIN_SECONDS = 300
DISPLAY_NAME_MAX_LENGTH = 120
# The map server's own ID formats. Only values in these forms go into a map server URL path.
MAP_ID_PATTERN = re.compile(r"^map-[0-9a-f]{20}$")
FEATURE_ID_PATTERN = re.compile(r"^F-\d{4,7}$")
CHANGE_ID_PATTERN = re.compile(r"^C-\d{6,8}$")
TILESET_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class SharedMapError(Exception):
    """A shared map call failed. ``message`` is safe to show to people and to the model."""

    def __init__(self, status: int, code: str, message: str, findings: Optional[List[Dict[str, Any]]] = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        # Why each refused operation was refused (map_operations.finding). Empty for every other failure.
        self.findings = findings or []


def get_shared_map_server_config(settings: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, str]]:
    """The map server's URL and token audience, or None when shared maps are off or not configured."""
    settings = settings if settings is not None else get_settings()
    if not (settings or {}).get("enable_shared_map_server"):
        return None
    try:
        url = normalize_map_server_url(settings.get("shared_map_server_url"))
        audience = normalize_map_server_audience(settings.get("shared_map_server_audience"))
    except ValueError:
        return None
    if not url or not audience:
        return None
    return {"url": url, "audience": audience}


def require_shared_map_server_config(settings: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    config = get_shared_map_server_config(settings)
    if config is None:
        raise SharedMapError(
            503,
            "shared_maps_unavailable",
            "The shared map server isn't turned on. An admin can turn it on in Admin Settings > Actions.",
        )
    return config


@dataclass(frozen=True)
class MapActor:
    """Who a map call acts for, and the scope SimpleChat vouches for."""

    user_id: str
    scope: str
    can_write: bool
    conversation_id: str = ""
    display_name: str = ""
    message_id: str = ""
    run_id: str = ""
    agent_name: str = ""
    via: str = VIA_CONVERSATION
    # Whether the person may restore a version and undo a change: a group's Owner and Admins, or a map's own owner.
    can_restore: bool = False
    # The conversation the actor was resolved from, so callers don't read it again. Never sent.
    conversation: Optional[Dict[str, Any]] = field(default=None, repr=False, compare=False)

    def header_payload(self, *, write: bool, restore: bool = False) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "user_id": self.user_id,
            "scope": self.scope,
            "access": "write" if write and self.can_write else "read",
        }
        if self.display_name:
            payload["display_name"] = self.display_name[:DISPLAY_NAME_MAX_LENGTH]
        for name in ("conversation_id", "message_id", "run_id"):
            value = getattr(self, name)
            if value:
                payload[name] = value
        if self.via != VIA_CONVERSATION:
            payload["via"] = self.via
        if self.agent_name:
            payload["agent"] = {"name": self.agent_name[:DISPLAY_NAME_MAX_LENGTH]}
        if restore and self.can_restore:
            # Sent with a restore or an undo only, because an older map server refuses a field it doesn't know.
            payload["can_restore"] = True
        return payload


def encode_actor(payload: Dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _read_conversation(conversation_id: str) -> Dict[str, Any]:
    try:
        return cosmos_conversations_container.read_item(item=conversation_id, partition_key=conversation_id)
    except CosmosResourceNotFoundError as exc:
        raise SharedMapError(404, "conversation_not_found", "Conversation not found.") from exc


def _conversation_group_id(conversation: Dict[str, Any], access: Dict[str, Any]) -> str:
    """The group a conversation belongs to, when it's a group collaboration conversation."""
    group_id = str(access.get("group_id") or "").strip()
    if group_id:
        return group_id
    shared = access.get("collaboration_conversation")
    if shared is None and access.get("is_collaboration_source"):
        shared = get_collaboration_conversation_for_source(conversation)
    if shared and is_group_collaboration_conversation(shared):
        return str((shared.get("scope") or {}).get("group_id") or "").strip()
    return ""


def resolve_map_actor(
    user_id: str,
    conversation_id: str,
    *,
    display_name: str = "",
    message_id: str = "",
    run_id: str = "",
    agent_name: str = "",
) -> MapActor:
    """Who a map call acts for in a conversation the person can open. Raises SharedMapError otherwise."""
    user_id = str(user_id or "").strip()
    conversation_id = str(conversation_id or "").strip()
    if not user_id:
        raise SharedMapError(401, "not_signed_in", "Sign in to use shared maps.")
    if not conversation_id:
        raise SharedMapError(400, "conversation_required", "Shared maps belong to a conversation.")
    conversation = _read_conversation(conversation_id)
    try:
        access = build_conversation_participation_context(user_id, conversation)
    except PermissionError as exc:
        # The same answer as a missing conversation, so the response doesn't confirm it exists.
        raise SharedMapError(404, "conversation_not_found", "Conversation not found.") from exc

    group_id = _conversation_group_id(conversation, access)
    if group_id:
        role = str(access.get("group_role") or "").strip()
        if not role:
            role = get_user_role_in_group(find_group_by_id(group_id), user_id) or ""
        if not role:
            raise SharedMapError(404, "conversation_not_found", "Conversation not found.")
        scope, can_write = f"group:{group_id}", role in GROUP_WRITE_ROLES
        can_restore = role in GROUP_RESTORE_ROLES
    elif access.get("is_owner", True):
        scope, can_write, can_restore = f"user:{user_id}", True, True
    else:
        # A shared personal conversation shows its owner's maps. The other people in it read them.
        owner_user_id = str(access.get("owner_user_id") or "").strip()
        if not owner_user_id:
            raise SharedMapError(404, "conversation_not_found", "Conversation not found.")
        scope, can_write, can_restore = f"user:{owner_user_id}", False, False

    return MapActor(
        user_id=user_id,
        scope=scope,
        can_write=can_write,
        can_restore=can_restore,
        conversation_id=conversation_id,
        display_name=str(display_name or "").strip(),
        message_id=str(message_id or "").strip(),
        run_id=str(run_id or "").strip(),
        agent_name=str(agent_name or "").strip(),
        conversation=conversation,
    )


class _TokenSource:
    """Tokens for the map server's audience from SimpleChat's own identity, reused until shortly before expiry."""

    def __init__(self, credential: Optional[Any] = None):
        self._credential = credential
        self._lock = threading.Lock()
        self._tokens: Dict[str, Tuple[str, float]] = {}

    def token(self, audience: str) -> str:
        with self._lock:
            cached = self._tokens.get(audience)
            if cached and cached[1] - TOKEN_REFRESH_MARGIN_SECONDS > time.time():
                return cached[0]
            if self._credential is None:
                self._credential = DefaultAzureCredential()
            access_token = self._credential.get_token(f"{audience}/.default")
            self._tokens[audience] = (access_token.token, float(access_token.expires_on))
            return access_token.token


_DEFAULT_TOKENS = _TokenSource()


class _ServerVersions:
    """The version each map server last reported, kept briefly so an upgrade is noticed without a restart."""

    def __init__(self):
        self._lock = threading.Lock()
        self._versions: Dict[str, Tuple[Tuple[int, ...], float]] = {}

    def get(self, base_url: str) -> Optional[Tuple[int, ...]]:
        with self._lock:
            known = self._versions.get(base_url)
        return known[0] if known and known[1] > time.time() else None

    def put(self, base_url: str, version: Tuple[int, ...]) -> None:
        keep = SERVER_VERSION_CACHE_SECONDS if version >= UPLOADED_RASTER_SERVER_VERSION else SERVER_VERSION_RETRY_SECONDS
        with self._lock:
            self._versions[base_url] = (version, time.time() + keep)


_SERVER_VERSIONS = _ServerVersions()


def parse_server_version(value: Any) -> Tuple[int, ...]:
    match = re.match(r"^(\d{1,6})\.(\d{1,6})\.(\d{1,6})", str(value or ""))
    return tuple(int(part) for part in match.groups()) if match else (0, 0, 0)


class MapServerClient:
    """Calls the shared map server for one actor. Every failure becomes a SharedMapError."""

    def __init__(
        self,
        config: Dict[str, str],
        *,
        token_source: Optional[_TokenSource] = None,
        session: Optional[Any] = None,
        versions: Optional[_ServerVersions] = None,
    ):
        self._versions = versions or _SERVER_VERSIONS
        self._base_url = config["url"]
        self._audience = config["audience"]
        self._tokens = token_source or _DEFAULT_TOKENS
        self._session = session or requests

    def server_version(self) -> Tuple[int, ...]:
        version = self._versions.get(self._base_url)
        if version is None:
            version = parse_server_version((self.request("GET", "/healthz", None) or {}).get("version"))
            self._versions.put(self._base_url, version)
        return version

    def require_artifact_support(self) -> None:
        """Refuse a call that an older map server would misread."""
        if self.server_version() < ARTIFACT_SERVER_VERSION:
            raise SharedMapError(
                503,
                "map_server_outdated",
                "Maps can't be opened from Documents until an admin updates the shared map server.",
            )

    def supports_layers(self) -> bool:
        return self.server_version() >= LAYER_SERVER_VERSION

    def require_layer_support(self) -> None:
        if not self.supports_layers():
            raise SharedMapError(
                503, "map_server_outdated",
                "Imagery can't be added to maps until an admin updates the shared map server.",
            )

    def require_data_layer_support(self, *, saved_file: bool = False) -> None:
        if self.server_version() < (SAVED_FILE_LAYER_SERVER_VERSION if saved_file else DATA_LAYER_SERVER_VERSION):
            raise SharedMapError(
                503, "map_server_outdated",
                "Files can't be drawn on shared maps until an admin updates the shared map server.",
            )

    def require_export_support(self) -> None:
        """Refuse an export from a map server that has no route for it, or that names every layer in the file."""
        if self.server_version() < EXPORT_SERVER_VERSION:
            raise SharedMapError(
                503, "map_server_outdated", "Maps can't be downloaded until an admin updates the shared map server.",
            )

    def _headers(self, actor: Optional[MapActor], *, write: bool, restore: bool = False) -> Dict[str, str]:
        if actor is not None and actor.via != VIA_CONVERSATION:
            self.require_artifact_support()
        try:
            token = self._tokens.token(self._audience)
        except Exception as exc:
            log_event(
                "[SHARED_MAPS] Couldn't get a token for the map server.",
                extra={"error_type": type(exc).__name__},
                level=logging.ERROR,
            )
            raise SharedMapError(502, "map_server_auth", "SimpleChat couldn't sign in to the shared map server.") from exc
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        if actor is not None:
            headers[ACTOR_HEADER] = encode_actor(actor.header_payload(write=write, restore=restore))
        return headers

    def _url(self, path: str) -> str:
        return f"{self._base_url}{path}"

    @staticmethod
    def _segment(value: str, pattern: "re.Pattern[str]", code: str, message: str) -> str:
        """One path segment of a map server URL, only when it has the map server's own ID format."""
        text = str(value or "")
        if not pattern.fullmatch(text):
            raise SharedMapError(400, code, message)
        return quote(text, safe="")

    def _map(self, map_id: str) -> str:
        return self._segment(map_id, MAP_ID_PATTERN, "invalid_map_id", "That isn't a shared map ID.")

    def _feature(self, feature_id: str) -> str:
        return self._segment(feature_id, FEATURE_ID_PATTERN, "invalid_feature_id", "Feature IDs look like F-0001.")

    def _layer(self, layer_id: str) -> str:
        return self._segment(layer_id, LAYER_ID_PATTERN, "invalid_layer_id", "Layer IDs look like L-0001.")

    @staticmethod
    def _error_from(response: Any) -> SharedMapError:
        try:
            body = response.json()
        except ValueError:
            body = {}
        code = str((body or {}).get("error") or "map_server_error")
        status = int(response.status_code)
        if status in (401, 403) and code in ("unauthorized", "caller_not_allowed", "map_server_error"):
            log_event(
                "[SHARED_MAPS] The map server refused SimpleChat's identity.",
                extra={"status": status, "error_code": code},
                level=logging.ERROR,
            )
            return SharedMapError(502, "map_server_auth", "The shared map server didn't accept SimpleChat's identity.")
        if status >= 500:
            log_event(
                "[SHARED_MAPS] The map server failed a request.",
                extra={"status": status, "error_code": code},
                level=logging.WARNING,
            )
            return SharedMapError(502, code, "The shared map server couldn't complete the request. Try again.")
        # The map server writes its 4xx messages for people, and never includes stored data or exception text.
        message = str((body or {}).get("message") or "The shared map server refused the request.")[:500]
        findings = (body or {}).get("details") if code == "operations_refused" else None
        return SharedMapError(status, code, message, findings)

    def request(
        self,
        method: str,
        path: str,
        actor: Optional[MapActor],
        *,
        write: bool = False,
        body: Optional[Dict[str, Any]] = None,
        params: Optional[Dict[str, Any]] = None,
        if_match: str = "",
        restore: bool = False,
    ) -> Dict[str, Any]:
        headers = self._headers(actor, write=write, restore=restore)
        if if_match:
            headers["If-Match"] = if_match
        try:
            response = self._session.request(
                method,
                self._url(path),
                headers=headers,
                json=body,
                params={key: value for key, value in (params or {}).items() if value not in (None, "")},
                timeout=REQUEST_TIMEOUT_SECONDS,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            log_event(
                "[SHARED_MAPS] The map server couldn't be reached.",
                extra={"error_type": type(exc).__name__},
                level=logging.WARNING,
            )
            raise SharedMapError(502, "map_server_unreachable", "The shared map server couldn't be reached.") from exc
        if response.status_code >= 400:
            raise self._error_from(response)
        try:
            return response.json()
        except ValueError as exc:
            raise SharedMapError(502, "map_server_error", "The shared map server sent an unreadable answer.") from exc

    # --- Maps -------------------------------------------------------------------------------------

    def create_map(self, actor: MapActor, body: Dict[str, Any]) -> Dict[str, Any]:
        return self.request("POST", "/v1/maps", actor, write=True, body=body)

    def list_maps(self, actor: MapActor, conversation_id: str = "") -> Dict[str, Any]:
        return self.request("GET", "/v1/maps", actor, params={"conversation_id": conversation_id})

    def get_map(self, actor: MapActor, map_id: str) -> Dict[str, Any]:
        return self.request("GET", f"/v1/maps/{self._map(map_id)}", actor)

    def list_all_maps(self, actor: MapActor, *, cursor: str = "", limit: int = 100) -> Dict[str, Any]:
        """Maps of every scope, a page at a time. Only for a background job's actor."""
        self.require_artifact_support()
        return self.request("GET", "/v1/maps:all", actor, params={"cursor": cursor, "limit": limit})

    def update_map(self, actor: MapActor, map_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
        return self.request("PATCH", f"/v1/maps/{self._map(map_id)}", actor, write=True, body=body)

    def archive_map(self, actor: MapActor, map_id: str) -> Dict[str, Any]:
        """Stop a map for good. It stays readable, and archiving it again changes nothing."""
        self.require_artifact_support()
        return self.request("POST", f"/v1/maps/{self._map(map_id)}:archive", actor, write=True)

    def list_features(
        self, actor: MapActor, map_id: str, *, cursor: str = "", limit: int = 200, status: str = "active",
        ids: Iterable[str] = (), phase_id: str = "", category: str = "", kind: str = "",
    ) -> Dict[str, Any]:
        return self.request(
            "GET", f"/v1/maps/{self._map(map_id)}/features", actor,
            params={
                "cursor": cursor, "limit": limit, "status": status, "ids": ",".join(ids), "phase_id": phase_id,
                "category": category, "kind": kind,
            },
        )

    def link_conversation(self, actor: MapActor, map_id: str, conversation_id: str) -> Dict[str, Any]:
        return self.request(
            "POST", f"/v1/maps/{self._map(map_id)}/links", actor, write=True,
            body={"conversation_id": conversation_id},
        )

    def start_phase(self, actor: MapActor, map_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
        return self.request("POST", f"/v1/maps/{self._map(map_id)}/phases", actor, write=True, body=body)

    def add_features(self, actor: MapActor, map_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
        return self.request("POST", f"/v1/maps/{self._map(map_id)}/features:batch", actor, write=True, body=body)

    def update_feature(self, actor: MapActor, map_id: str, feature_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
        return self.request(
            "PATCH", f"/v1/maps/{self._map(map_id)}/features/{self._feature(feature_id)}", actor,
            write=True, body=body,
        )

    def retract_feature(self, actor: MapActor, map_id: str, feature_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
        return self.request(
            "POST", f"/v1/maps/{self._map(map_id)}/features/{self._feature(feature_id)}:retract", actor,
            write=True, body=body,
        )

    def apply_operations(
        self, actor: MapActor, map_id: str, operations: List[Dict[str, Any]], *,
        note: str = "", origin: str = "", if_match: str = "", request_id: str = "",
    ) -> Dict[str, Any]:
        """Apply typed operations as one version of the map, or none of them.

        A refusal is a SharedMapError with code ``operations_refused`` and a finding for each operation at fault,
        whether it was refused here, before anything is sent, or by the map server.
        """
        checked, findings = normalize_operations(operations)
        if findings:
            raise SharedMapError(422, "operations_refused", "Nothing was changed, because some of it can't be done.", findings)
        if self.server_version() < OPERATIONS_SERVER_VERSION:
            raise SharedMapError(
                503, "map_server_outdated", "This map can't be changed here until an admin updates the shared map server.",
            )
        return self.request(
            "POST", f"/v1/maps/{self._map(map_id)}:apply", actor, write=True, if_match=if_match,
            body={"operations": checked, "note": note, "origin": origin, **({"request_id": request_id} if request_id else {})},
        )

    # A large restore or undo answers status "in_progress". The same call again carries on with it.

    def supports_ask_ai(self) -> bool:
        return self.server_version() >= ASK_AI_SERVER_VERSION

    def supports_restore(self) -> bool:
        return self.server_version() >= RESTORE_SERVER_VERSION

    def _require_restore_support(self) -> None:
        if not self.supports_restore():
            raise SharedMapError(
                503, "map_server_outdated", "Maps can't be restored until an admin updates the shared map server.",
            )

    def restore_map(self, actor: MapActor, map_id: str, to_version: int, *, if_match: str = "") -> Dict[str, Any]:
        self._require_restore_support()
        return self.request(
            "POST", f"/v1/maps/{self._map(map_id)}:restore", actor, write=True, restore=True, if_match=if_match,
            body={"to_version": int(to_version)},
        )

    def undo_change(self, actor: MapActor, map_id: str, change_id: str) -> Dict[str, Any]:
        self._require_restore_support()
        change = self._segment(change_id, CHANGE_ID_PATTERN, "invalid_change_id", "Change IDs look like C-000001.")
        return self.request(
            "POST", f"/v1/maps/{self._map(map_id)}/changes/{change}:undo", actor, write=True, restore=True,
        )

    # Imagery layers need map server 0.4.0. The layer is checked here as well, so one that breaks the contract is
    # never sent.

    def add_layer(self, actor: MapActor, map_id: str, layer: Dict[str, Any]) -> Dict[str, Any]:
        try:
            body = {"layer": normalize_layer(layer)}
        except LayerContractError as exc:
            raise SharedMapError(400, "invalid_layer", str(exc)) from exc
        if body["layer"]["source"]["type"] == SOURCE_UPLOADED_RASTER and self.server_version() < UPLOADED_RASTER_SERVER_VERSION:
            raise SharedMapError(
                503, "map_server_outdated",
                "Uploaded GeoTIFF files can't be added to shared maps until an admin updates the shared map server.",
            )
        return self.request("POST", f"/v1/maps/{self._map(map_id)}/layers", actor, write=True, body=body)

    def list_layers(self, actor: MapActor, map_id: str, *, include_removed: bool = False) -> Dict[str, Any]:
        """The map's layers. A map server before 0.13.0 leaves out removed ones even when they are asked for."""
        return self.request(
            "GET", f"/v1/maps/{self._map(map_id)}/layers", actor, params={"include_removed": "true"} if include_removed else None,
        )

    def update_layer(self, actor: MapActor, map_id: str, layer_id: str, changes: Dict[str, Any]) -> Dict[str, Any]:
        try:
            body = {"changes": normalize_layer_changes(changes)}
        except LayerContractError as exc:
            raise SharedMapError(400, "invalid_layer", str(exc)) from exc
        return self.request(
            "PATCH", f"/v1/maps/{self._map(map_id)}/layers/{self._layer(layer_id)}", actor, write=True, body=body,
        )

    def remove_layer(self, actor: MapActor, map_id: str, layer_id: str, reason: str) -> Dict[str, Any]:
        return self.request(
            "POST", f"/v1/maps/{self._map(map_id)}/layers/{self._layer(layer_id)}:remove", actor,
            write=True, body={"reason": reason},
        )

    def list_changes(self, actor: MapActor, map_id: str, *, since_version: int = 0, limit: int = 100) -> Dict[str, Any]:
        return self.request(
            "GET", f"/v1/maps/{self._map(map_id)}/changes", actor,
            params={"since_version": since_version, "limit": limit},
        )

    def snapshot(
        self, actor: MapActor, map_id: str, *, as_of_version: Optional[int] = None, phases: str = ""
    ) -> Dict[str, Any]:
        return self.request(
            "GET", f"/v1/maps/{self._map(map_id)}/snapshot", actor,
            params={"as_of_version": as_of_version, "phases": phases},
        )

    def export(
        self, actor: MapActor, map_id: str, file_format: str, *, as_of_version: Optional[int] = None, phases: str = "",
        include_retracted: bool = False, title: str = "",
    ) -> Tuple[str, bytes]:
        """The map as a file in one of ``EXPORT_MEDIA_TYPES``, with the name the map server gives it."""
        if file_format not in EXPORT_MEDIA_TYPES:
            raise SharedMapError(400, "invalid_request", "format must be geojson or kml.")
        self.require_export_support()
        params = {
            "format": file_format, "as_of_version": as_of_version, "phases": phases, "title": title,
            "include_retracted": "true" if include_retracted else "",
        }
        try:
            response = self._session.request(
                "GET", self._url(f"/v1/maps/{self._map(map_id)}/export"),
                headers=self._headers(actor, write=False),
                params={key: value for key, value in params.items() if value not in (None, "")},
                timeout=REQUEST_TIMEOUT_SECONDS, allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise SharedMapError(502, "map_server_unreachable", "The shared map server couldn't be reached.") from exc
        if response.status_code >= 400:
            raise self._error_from(response)
        named = EXPORT_FILE_NAME_PATTERN.search(str(response.headers.get("Content-Disposition") or ""))
        return (named[1] if named else "map") + f".{file_format}", response.content

    # --- Location lookups -------------------------------------------------------------------------

    def lookup(self, operation: str, body: Dict[str, Any]) -> Dict[str, Any]:
        """Azure Maps' answer to a lookup, asked with the map server's identity. It acts for no one, so no actor goes."""
        if operation not in LOOKUP_OPERATIONS:
            raise ValueError(f"Unknown lookup operation: {operation}")
        return self.request("POST", f"/v1/{operation}", None, body=body)

    # --- Streams and tiles ------------------------------------------------------------------------

    def open_events(self, actor: MapActor, map_id: str, *, since_version: Optional[int] = None, last_event_id: str = "") -> Any:
        """The map's change events as an open streaming response. The caller closes it."""
        headers = self._headers(actor, write=False)
        headers["Accept"] = "text/event-stream"
        if last_event_id.isdigit():
            headers["Last-Event-ID"] = last_event_id
        try:
            response = self._session.request(
                "GET",
                self._url(f"/v1/maps/{self._map(map_id)}/events"),
                headers=headers,
                params={} if since_version is None else {"since_version": since_version},
                timeout=EVENT_STREAM_TIMEOUT_SECONDS,
                stream=True,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise SharedMapError(502, "map_server_unreachable", "The shared map server couldn't be reached.") from exc
        if response.status_code >= 400:
            try:
                raise self._error_from(response)
            finally:
                response.close()
        return response

    def tile(self, tileset: str, z: int, x: int, y: int) -> Tuple[bytes, str]:
        try:
            response = self._session.request(
                "GET",
                self._url(f"/v1/tiles/{self._segment(tileset, TILESET_PATTERN, "invalid_tileset", "Unknown tile set.")}/{int(z)}/{int(x)}/{int(y)}"),
                headers=self._headers(None, write=False),
                timeout=REQUEST_TIMEOUT_SECONDS,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise SharedMapError(502, "map_server_unreachable", "The shared map server couldn't be reached.") from exc
        if response.status_code >= 400:
            raise self._error_from(response)
        media_type = str(response.headers.get("Content-Type") or "image/png").split(";")[0].strip().lower()
        if media_type not in ("image/png", "image/jpeg", "image/webp"):
            raise SharedMapError(502, "map_server_error", "The shared map server sent something other than a tile.")
        return response.content, media_type


def relay_event_stream(response: Any) -> Iterator[bytes]:
    """Pass the map server's change events through unchanged, and close the upstream when the browser leaves."""
    try:
        for chunk in response.iter_content(chunk_size=None):
            if chunk:
                yield chunk
    except requests.RequestException:
        yield b"event: end\ndata: {}\n\n"
    finally:
        response.close()
