# functions_azure_maps.py
"""Shared Azure Maps constants and secure tile proxy helpers."""

import base64
import hashlib
import json
import logging
import re
import threading
import time
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple, Union
from urllib.parse import parse_qs, quote_plus, urlparse

from azure.core.exceptions import AzureError
from azure.identity import DefaultAzureCredential
from cryptography.fernet import Fernet, InvalidToken

from config import SECRET_KEY
from functions_appinsights import log_event
from functions_map_layer_access import without_hidden_layers
from functions_map_layer_tokens import renew_layer_tile_token


AZURE_MAPS_PLUGIN_TYPE = "azure_maps_openlayers"
AZURE_MAPS_PLUGIN_DISPLAY_NAME = "Azure Maps (OpenLayers)"
AZURE_MAPS_RENDER_TYPE = "azure_maps_openlayers"
AZURE_MAPS_DEFAULT_ENDPOINT = "https://atlas.microsoft.com"
# Azure Maps' own hosts: global, kept in the US, kept in the EU, and Azure Government. Tiles load only from these.
AZURE_MAPS_ENDPOINTS = (
    AZURE_MAPS_DEFAULT_ENDPOINT,
    "https://us.atlas.microsoft.com",
    "https://eu.atlas.microsoft.com",
    "https://atlas.azure.us",
)
# The same for Azure Government.
AZURE_MAPS_TOKEN_SCOPE = "https://atlas.microsoft.com/.default"
AZURE_MAPS_TOKEN_REFRESH_MARGIN_SECONDS = 300
AZURE_MAPS_TILE_API_VERSION = "2024-04-01"
# The lookup services' versions (functions_azure_maps_services.py). The map server pins the same ones.
AZURE_MAPS_GEOCODE_API_VERSION = "2025-01-01"
# The later Search versions have no points of interest, so nearby search stays on 1.0.
AZURE_MAPS_SEARCH_API_VERSION = "1.0"
AZURE_MAPS_ROUTE_API_VERSION = "2025-01-01"
AZURE_MAPS_TIMEZONE_API_VERSION = "1.0"
AZURE_MAPS_DEFAULT_TILESET_ID = "microsoft.base.road"
AZURE_MAPS_DEFAULT_LANGUAGE = "en-US"
AZURE_MAPS_DEFAULT_VIEW = "Auto"
AZURE_MAPS_TILE_PROXY_ROUTE = "/api/azure-maps/tile"
AZURE_MAPS_TILE_TOKEN_TTL_MINUTES = 240
AZURE_MAPS_TILE_ATTRIBUTION = "© Microsoft Corporation © OpenStreetMap contributors"
AZURE_MAPS_INLINE_BLOCK_PREFIX = "{{map:"
# Where an Azure Maps action draws its maps: straight from Azure Maps with the action's key, one map per
# message, or on SimpleChat's shared map server, one persistent map per piece of work (functions_shared_maps.py).
AZURE_MAPS_SOURCE_DIRECT = "azure_maps"
AZURE_MAPS_SOURCE_SHARED_SERVER = "shared_map_server"
AZURE_MAPS_SOURCES = (AZURE_MAPS_SOURCE_DIRECT, AZURE_MAPS_SOURCE_SHARED_SERVER)
# The groups of lookup functions an action can turn on, and what each one adds. Every lookup is billed.
AZURE_MAPS_LOOKUP_GROUPS = {
    "place_lookup": ("find_place", "describe_location", "get_timezone"),
    "routing": ("get_route", "get_reachable_area"),
    "nearby_search": ("search_nearby",),
}

_CLIENT_ID_PATTERN = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def _additional_fields(manifest: Any) -> Dict[str, Any]:
    manifest = manifest if isinstance(manifest, dict) else {}
    fields = manifest.get("additionalFields") or manifest.get("additional_fields") or {}
    return fields if isinstance(fields, dict) else {}


def get_azure_maps_source(manifest: Any) -> str:
    """The map source an Azure Maps action uses. Actions saved before the choice existed call Azure Maps."""
    source = str(_additional_fields(manifest).get("map_source") or "").strip().lower()
    return source if source in AZURE_MAPS_SOURCES else AZURE_MAPS_SOURCE_DIRECT


def normalize_lookup_groups(raw_groups: Any) -> Dict[str, bool]:
    """Each lookup group and whether it is on. Only a true value turns one on."""
    raw_groups = raw_groups if isinstance(raw_groups, dict) else {}
    return {group: raw_groups.get(group) is True for group in AZURE_MAPS_LOOKUP_GROUPS}


def get_lookup_function_names(manifest: Any) -> Tuple[str, ...]:
    """The lookup functions an action turned on. Actions saved before the switches existed have none."""
    groups = normalize_lookup_groups(_additional_fields(manifest).get("lookup_groups"))
    return tuple(name for group, names in AZURE_MAPS_LOOKUP_GROUPS.items() if groups[group] for name in names)


def normalize_azure_maps_client_id(value: Any) -> str:
    """The Azure Maps account's client ID, or an empty string when the value isn't one."""
    text = str(value or "").strip().lower()
    return text if _CLIENT_ID_PATTERN.fullmatch(text) else ""


def is_azure_maps_endpoint(endpoint: Any) -> bool:
    """Whether an endpoint is one of Azure Maps' own hosts, over https and with nothing else in it."""
    return str(endpoint or "").strip().rstrip("/").lower() in AZURE_MAPS_ENDPOINTS


def get_azure_maps_sign_in(manifest: Any) -> Dict[str, str]:
    """How a direct Azure Maps action signs in: its subscription key, or SimpleChat's managed identity.

    Raises ValueError, with a message that is safe to show, when the action's sign-in isn't complete.
    """
    manifest = manifest if isinstance(manifest, dict) else {}
    auth = manifest.get("auth") if isinstance(manifest.get("auth"), dict) else {}
    endpoint = str(manifest.get("endpoint") or AZURE_MAPS_DEFAULT_ENDPOINT).strip().rstrip("/")
    if auth.get("type") == "identity":
        client_id = normalize_azure_maps_client_id(_additional_fields(manifest).get("azure_maps_client_id"))
        if not client_id:
            raise ValueError("This action needs the Azure Maps account's client ID to use managed identity.")
        if not is_azure_maps_endpoint(endpoint):
            # Any other host would be sent a token for SimpleChat's own identity.
            raise ValueError("Managed identity works only with Azure Maps' own service addresses.")
        return {"client_id": client_id, "endpoint": endpoint.lower()}
    key = str(auth.get("key") or "").strip()
    if not key:
        raise ValueError("An Azure Maps subscription key is required for this action.")
    return {"subscription_key": key, "endpoint": endpoint}


class _IdentityTokens:
    """Azure Maps tokens for SimpleChat's own identity, reused until shortly before they expire."""

    def __init__(self, credential: Optional[Any] = None):
        self._credential = credential
        self._lock = threading.Lock()
        self._token, self._expires_on = "", 0.0

    def token(self) -> str:
        with self._lock:
            if self._expires_on - AZURE_MAPS_TOKEN_REFRESH_MARGIN_SECONDS <= time.time():
                if self._credential is None:
                    self._credential = DefaultAzureCredential()
                access = self._credential.get_token(AZURE_MAPS_TOKEN_SCOPE)
                self._token, self._expires_on = access.token, float(access.expires_on)
            return self._token


_IDENTITY_TOKENS = _IdentityTokens()


def build_sign_in_headers(sign_in: Dict[str, Any]) -> Dict[str, str]:
    """The headers that sign a call in to Azure Maps. Credentials never go in a URL.

    Raises ValueError, with a message that is safe to show, when the identity can't get a token.
    """
    if not sign_in.get("client_id"):
        return {"subscription-key": str(sign_in["subscription_key"])}
    try:
        token = _IDENTITY_TOKENS.token()
    except AzureError as exc:
        log_event(
            "[AZURE_MAPS] SimpleChat's identity couldn't get an Azure Maps token.",
            extra={"error_type": type(exc).__name__},
            level=logging.ERROR,
        )
        raise ValueError("SimpleChat's managed identity couldn't sign in to Azure Maps.") from exc
    return {"Authorization": f"Bearer {token}", "x-ms-client-id": str(sign_in["client_id"])}


def _build_fernet_cipher() -> Fernet:
    normalized_secret = str(SECRET_KEY or "").encode("utf-8")
    derived_key = base64.urlsafe_b64encode(hashlib.sha256(normalized_secret).digest())
    return Fernet(derived_key)


def _tile_credential(source: Dict[str, Any]) -> Dict[str, str]:
    """The sign-in a tile token carries, or an empty dict. Tokens from before 1.0.347 hold only a key."""
    client_id = normalize_azure_maps_client_id(source.get("client_id"))
    key = str(source.get("subscription_key") or "").strip()
    credential = {"client_id": client_id} if client_id else {"subscription_key": key} if key else {}
    endpoint = str(source.get("endpoint") or "").strip().rstrip("/").lower()
    if credential and endpoint != AZURE_MAPS_DEFAULT_ENDPOINT and is_azure_maps_endpoint(endpoint):
        credential["endpoint"] = endpoint
    return credential


def create_tile_proxy_token(
    sign_in: Union[str, Dict[str, Any]],
    *,
    expires_in_minutes: int = AZURE_MAPS_TILE_TOKEN_TTL_MINUTES,
) -> str:
    """An encrypted, short-lived token that lets the browser load tiles without the action's credentials.

    ``sign_in`` is what ``get_azure_maps_sign_in`` returns, or a subscription key. With managed identity
    the token holds only the account's client ID; SimpleChat signs in when the tile is loaded.
    """
    sign_in = sign_in if isinstance(sign_in, dict) else {"subscription_key": sign_in}
    credential = _tile_credential(sign_in)
    if not credential:
        raise ValueError("Azure Maps subscription key is required.")

    ttl_minutes = max(1, int(expires_in_minutes or AZURE_MAPS_TILE_TOKEN_TTL_MINUTES))
    payload = {
        **credential,
        "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=ttl_minutes)).isoformat(),
    }
    encrypted_payload = _build_fernet_cipher().encrypt(json.dumps(payload).encode("utf-8"))
    return encrypted_payload.decode("utf-8")


def decode_tile_proxy_token(tile_proxy_token: str, *, allow_expired: bool = False) -> Optional[Dict[str, Any]]:
    normalized_token = str(tile_proxy_token or "").strip()
    if not normalized_token:
        return None

    try:
        decrypted_payload = _build_fernet_cipher().decrypt(normalized_token.encode("utf-8"))
        payload = json.loads(decrypted_payload.decode("utf-8"))
    except InvalidToken:
        log_event("[AZURE_MAPS] Rejected an invalid Azure Maps tile proxy token.", level=logging.WARNING)
        return None
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        log_event(f"[AZURE_MAPS] Failed to decode Azure Maps tile proxy token payload: {exc}", level=logging.WARNING)
        return None

    credential = _tile_credential(payload)
    expires_at_raw = str(payload.get("expires_at") or "").strip()
    if not credential or not expires_at_raw:
        return None

    try:
        expires_at = datetime.fromisoformat(expires_at_raw.replace("Z", "+00:00"))
    except ValueError:
        log_event("[AZURE_MAPS] Azure Maps tile proxy token had an invalid expiration timestamp.", level=logging.WARNING)
        return None

    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)

    is_expired = expires_at <= datetime.now(timezone.utc)
    if is_expired and not allow_expired:
        log_event("[AZURE_MAPS] Rejected an expired Azure Maps tile proxy token.", level=logging.INFO)
        return None

    return {
        **credential,
        "expires_at": expires_at.isoformat(),
        "is_expired": is_expired,
    }


def refresh_tile_proxy_token(
    tile_proxy_token: str,
    *,
    expires_in_minutes: int = AZURE_MAPS_TILE_TOKEN_TTL_MINUTES,
) -> Optional[str]:
    token_payload = decode_tile_proxy_token(tile_proxy_token, allow_expired=True)
    if not token_payload:
        return None

    return create_tile_proxy_token(token_payload, expires_in_minutes=expires_in_minutes)


def build_tile_proxy_url_template(
    tile_proxy_token: str,
    *,
    tileset_id: str = AZURE_MAPS_DEFAULT_TILESET_ID,
    language: str = AZURE_MAPS_DEFAULT_LANGUAGE,
    view: str = AZURE_MAPS_DEFAULT_VIEW,
    tile_size: int = 256,
) -> str:
    normalized_tile_size = 512 if int(tile_size or 256) == 512 else 256
    encoded_token = quote_plus(str(tile_proxy_token or "").strip())
    encoded_tileset = quote_plus(str(tileset_id or AZURE_MAPS_DEFAULT_TILESET_ID).strip())
    encoded_language = quote_plus(str(language or AZURE_MAPS_DEFAULT_LANGUAGE).strip())
    encoded_view = quote_plus(str(view or AZURE_MAPS_DEFAULT_VIEW).strip())

    return (
        f"{AZURE_MAPS_TILE_PROXY_ROUTE}"
        f"?token={encoded_token}"
        f"&api-version={AZURE_MAPS_TILE_API_VERSION}"
        f"&tilesetId={encoded_tileset}"
        f"&zoom={{z}}"
        f"&x={{x}}"
        f"&y={{y}}"
        f"&tileSize={normalized_tile_size}"
        f"&language={encoded_language}"
        f"&view={encoded_view}"
    )


def refresh_tile_proxy_url_template(tile_url_template: str) -> Optional[str]:
    normalized_tile_url_template = str(tile_url_template or "").strip()
    if not normalized_tile_url_template:
        return None

    parsed_url = urlparse(normalized_tile_url_template)
    query_params = parse_qs(parsed_url.query)
    current_token = str((query_params.get("token") or [""])[0] or "").strip()
    if not current_token:
        return None

    refreshed_token = refresh_tile_proxy_token(current_token)
    if not refreshed_token:
        return None

    raw_tile_size = str((query_params.get("tileSize") or ["256"])[0] or "256").strip()
    try:
        tile_size = int(raw_tile_size)
    except ValueError:
        tile_size = 256

    return build_tile_proxy_url_template(
        refreshed_token,
        tileset_id=str((query_params.get("tilesetId") or [AZURE_MAPS_DEFAULT_TILESET_ID])[0] or AZURE_MAPS_DEFAULT_TILESET_ID).strip(),
        language=str((query_params.get("language") or [AZURE_MAPS_DEFAULT_LANGUAGE])[0] or AZURE_MAPS_DEFAULT_LANGUAGE).strip(),
        view=str((query_params.get("view") or [AZURE_MAPS_DEFAULT_VIEW])[0] or AZURE_MAPS_DEFAULT_VIEW).strip(),
        tile_size=tile_size,
    )


def refresh_azure_maps_map_payload(map_payload: Any, user_id: str = "") -> Any:
    """A saved map with links that work now: a new basemap token, and new layer tokens for ``user_id``.

    Pass ``user_id`` only for a map in a citation, after checking that the person may read its message. Text
    in a message can be typed by anyone, so a map found there never gets imagery. Layers this person may not
    see are left out and counted.
    """
    if not isinstance(map_payload, dict):
        return map_payload

    refreshed_tile_url_template = refresh_tile_proxy_url_template(map_payload.get("tile_url_template"))
    layers = map_payload.get("layers") if user_id and isinstance(map_payload.get("layers"), list) else None
    if not refreshed_tile_url_template and not layers:
        return map_payload

    refreshed_payload = deepcopy(map_payload)
    if refreshed_tile_url_template:
        refreshed_payload["tile_url_template"] = refreshed_tile_url_template
    if layers:
        refreshed_payload["layers"] = [
            {**layer, "tile_token": renew_layer_tile_token(layer.get("tile_token"), user_id)}
            for layer in layers if isinstance(layer, dict)
        ]
        refreshed_payload = without_hidden_layers(refreshed_payload, user_id)
    return refreshed_payload


def refresh_azure_maps_function_result(function_result: Any, user_id: str = "") -> Any:
    if function_result is None:
        return function_result

    parsed_result = function_result
    was_serialized = False
    if isinstance(function_result, str):
        # Most tool results are not maps, and some are large, so only parse likely candidates.
        if AZURE_MAPS_RENDER_TYPE not in function_result:
            return function_result
        try:
            parsed_result = json.loads(function_result)
            was_serialized = True
        except json.JSONDecodeError:
            return function_result

    if not isinstance(parsed_result, dict):
        return function_result

    if parsed_result.get("render_type") != AZURE_MAPS_RENDER_TYPE:
        return function_result

    map_payload = parsed_result.get("map_payload")
    refreshed_map_payload = refresh_azure_maps_map_payload(map_payload, user_id)
    if refreshed_map_payload == map_payload:
        return function_result

    refreshed_result = deepcopy(parsed_result)
    refreshed_result["map_payload"] = refreshed_map_payload
    if was_serialized:
        return json.dumps(refreshed_result, ensure_ascii=False)

    return refreshed_result


def refresh_azure_maps_citation_payload(citation: Any, user_id: str = "") -> Any:
    if not isinstance(citation, dict):
        return citation

    refreshed_function_result = refresh_azure_maps_function_result(citation.get("function_result"), user_id)
    if refreshed_function_result == citation.get("function_result"):
        return citation

    refreshed_citation = deepcopy(citation)
    refreshed_citation["function_result"] = refreshed_function_result
    return refreshed_citation


def refresh_azure_maps_citation_payloads(citations: Any, user_id: str = "") -> Any:
    if not isinstance(citations, list):
        return citations

    return [refresh_azure_maps_citation_payload(citation, user_id) for citation in citations]


def refresh_azure_maps_message_citations(messages: Any, user_id: str = "") -> Any:
    """Return messages whose stored map citations carry a fresh tile proxy token.

    Tile tokens expire, so a map in an older message only loads its tiles if the
    token is reissued when the message is read.
    """
    if not isinstance(messages, list):
        return messages

    refreshed_messages = []
    for message in messages:
        if isinstance(message, dict) and isinstance(message.get("agent_citations"), list):
            message = {
                **message,
                "agent_citations": refresh_azure_maps_citation_payloads(message["agent_citations"], user_id),
            }
        refreshed_messages.append(message)

    return refreshed_messages


def _find_inline_map_block_end(message_content: str, start_index: int) -> Optional[int]:
    payload_index = start_index + len(AZURE_MAPS_INLINE_BLOCK_PREFIX)
    if payload_index >= len(message_content) or message_content[payload_index] != "{":
        return None

    brace_depth = 0
    in_string = False
    is_escaped = False

    for current_index in range(payload_index, len(message_content)):
        current_character = message_content[current_index]

        if in_string:
            if is_escaped:
                is_escaped = False
            elif current_character == "\\":
                is_escaped = True
            elif current_character == '"':
                in_string = False
            continue

        if current_character == '"':
            in_string = True
            continue

        if current_character == "{":
            brace_depth += 1
            continue

        if current_character != "}":
            continue

        brace_depth -= 1
        if brace_depth == 0:
            closing_index = current_index + 1
            if closing_index < len(message_content) and message_content[closing_index] == "}":
                return closing_index + 1
            return None

    return None


def refresh_azure_maps_message_content(message_content: Any) -> Any:
    if not isinstance(message_content, str) or AZURE_MAPS_INLINE_BLOCK_PREFIX not in message_content:
        return message_content

    refreshed_content_parts = []
    current_position = 0
    content_changed = False

    while current_position < len(message_content):
        block_start = message_content.find(AZURE_MAPS_INLINE_BLOCK_PREFIX, current_position)
        if block_start == -1:
            refreshed_content_parts.append(message_content[current_position:])
            break

        refreshed_content_parts.append(message_content[current_position:block_start])
        block_end = _find_inline_map_block_end(message_content, block_start)
        if block_end is None:
            refreshed_content_parts.append(message_content[block_start:])
            break

        payload_start = block_start + len(AZURE_MAPS_INLINE_BLOCK_PREFIX)
        payload_text = message_content[payload_start:block_end - 1]

        try:
            parsed_payload = json.loads(payload_text)
        except json.JSONDecodeError:
            refreshed_content_parts.append(message_content[block_start:block_end])
            current_position = block_end
            continue

        refreshed_payload = refresh_azure_maps_map_payload(parsed_payload)
        if refreshed_payload != parsed_payload:
            content_changed = True

        refreshed_content_parts.append(
            f"{AZURE_MAPS_INLINE_BLOCK_PREFIX}{json.dumps(refreshed_payload, ensure_ascii=False)}}}"
        )
        current_position = block_end

    if not content_changed:
        return message_content

    return "".join(refreshed_content_parts)