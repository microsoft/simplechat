# shared_map_settings.py
"""Checks for the shared map server's admin settings, kept free of service imports so both admin
interfaces can validate a save with them (route_frontend_admin_settings.py, admin_settings_fields.py)."""

from typing import Any
from urllib.parse import urlsplit


LOCAL_HOSTS = ("localhost", "127.0.0.1", "[::1]", "::1")
AUDIENCE_MAX_LENGTH = 300


def normalize_map_server_url(raw_url: Any) -> str:
    """The map server's base URL: https, or http only on this machine. Raises ValueError otherwise."""
    candidate = str(raw_url or "").strip().rstrip("/")
    if not candidate:
        return ""
    try:
        parts = urlsplit(candidate)
    except ValueError as exc:
        raise ValueError("The map server URL is not a valid URL.") from exc
    host = (parts.hostname or "").lower()
    if not host or parts.query or parts.fragment or parts.username or parts.password:
        raise ValueError("Enter the map server URL without a query, fragment or credentials.")
    if parts.scheme == "https" or (parts.scheme == "http" and host in LOCAL_HOSTS):
        return candidate
    raise ValueError("The map server URL must use https.")


def normalize_map_server_audience(raw_audience: Any) -> str:
    audience = str(raw_audience or "").strip().rstrip("/")
    if audience.endswith("/.default"):
        audience = audience[: -len("/.default")]
    if any(character.isspace() for character in audience) or len(audience) > AUDIENCE_MAX_LENGTH:
        raise ValueError("The token audience is not valid.")
    return audience
