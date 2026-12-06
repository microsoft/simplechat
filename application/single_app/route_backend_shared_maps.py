# route_backend_shared_maps.py
"""Read-only routes for shared maps: the maps linked to a conversation, a map's snapshot, its change
events and its tiles.

The browser only ever talks to SimpleChat. Each route checks that the signed-in person can open the
conversation, works out the scope from it (functions_shared_maps.resolve_map_actor), and proxies the
read to the map server with SimpleChat's identity. The map server then refuses a map outside that
scope, so a map ID alone opens nothing. Agents write to maps through the Azure Maps action; nothing
here writes.
"""

import logging
import re

from flask import Response, jsonify, request, stream_with_context

from functions_appinsights import log_event
from functions_authentication import get_current_user_id, login_required, user_required
from functions_shared_maps import (
    MapServerClient,
    SharedMapError,
    get_shared_map_server_config,
    relay_event_stream,
    require_shared_map_server_config,
    resolve_map_actor,
)
from swagger_wrapper import get_auth_security, swagger_route


MAP_ID_PATTERN = re.compile(r"^map-[0-9a-f]{20}$")
CONVERSATION_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:@-]{1,128}$")
TILESET_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
PHASES_PATTERN = re.compile(r"^(P\d{1,3})(,P\d{1,3}){0,49}$")
MAX_TILE_ZOOM = 22
MAX_CHANGES_PAGE = 500


def _error(exc: SharedMapError):
    return jsonify({"error": exc.message, "error_code": exc.code}), exc.status


def _bad_request(message: str):
    return jsonify({"error": message, "error_code": "invalid_request"}), 400


def _optional_int(name: str, minimum: int, maximum: int):
    raw = str(request.args.get(name) or "").strip()
    if not raw:
        return None
    if not raw.isdigit() or not minimum <= int(raw) <= maximum:
        raise SharedMapError(400, "invalid_request", f"{name} must be a whole number from {minimum} to {maximum}.")
    return int(raw)


def _viewer(conversation_id: str):
    """The signed-in person, reading in the scope of a conversation they can open."""
    if not CONVERSATION_ID_PATTERN.fullmatch(conversation_id or ""):
        raise SharedMapError(400, "invalid_request", "A valid conversation_id is required.")
    return resolve_map_actor(get_current_user_id(), conversation_id)


def _require_map_id(map_id: str) -> None:
    if not MAP_ID_PATTERN.fullmatch(map_id or ""):
        raise SharedMapError(404, "not_found", "Map not found.")


def register_route_backend_shared_maps(bp):
    @bp.route("/api/conversations/<conversation_id>/shared-maps", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def list_conversation_shared_maps_api(conversation_id):
        """The shared maps linked to a conversation. Answers enabled=false when shared maps are off."""
        config = get_shared_map_server_config()
        if config is None:
            return jsonify({"enabled": False, "items": []}), 200
        try:
            actor = _viewer(conversation_id)
            items = (MapServerClient(config).list_maps(actor, conversation_id) or {}).get("items") or []
            return jsonify({"enabled": True, "can_write": actor.can_write, "items": items}), 200
        except SharedMapError as exc:
            return _error(exc)

    @bp.route("/api/shared-maps/<map_id>/snapshot", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def shared_map_snapshot_api(map_id):
        try:
            config = require_shared_map_server_config()
            _require_map_id(map_id)
            actor = _viewer(str(request.args.get("conversation_id") or ""))
            phases = str(request.args.get("phases") or "").strip()
            if phases and not PHASES_PATTERN.fullmatch(phases):
                return _bad_request("phases must be phase IDs such as P1,P2.")
            snapshot = MapServerClient(config).snapshot(
                actor, map_id, as_of_version=_optional_int("as_of_version", 1, 10_000_000), phases=phases,
            )
            return jsonify(snapshot), 200
        except SharedMapError as exc:
            return _error(exc)

    @bp.route("/api/shared-maps/<map_id>/changes", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def shared_map_changes_api(map_id):
        try:
            config = require_shared_map_server_config()
            _require_map_id(map_id)
            actor = _viewer(str(request.args.get("conversation_id") or ""))
            since_version = _optional_int("since_version", 0, 10_000_000) or 0
            limit = _optional_int("limit", 1, MAX_CHANGES_PAGE) or 100
            changes = MapServerClient(config).list_changes(actor, map_id, since_version=since_version, limit=limit)
            return jsonify(changes), 200
        except SharedMapError as exc:
            return _error(exc)

    @bp.route("/api/shared-maps/<map_id>/events", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def shared_map_events_api(map_id):
        """The map's change events, relayed as server-sent events. The browser reconnects by itself."""
        try:
            config = require_shared_map_server_config()
            _require_map_id(map_id)
            actor = _viewer(str(request.args.get("conversation_id") or ""))
            upstream = MapServerClient(config).open_events(
                actor,
                map_id,
                since_version=_optional_int("since_version", 0, 10_000_000),
                last_event_id=str(request.headers.get("Last-Event-ID") or "").strip()[:16],
            )
        except SharedMapError as exc:
            return _error(exc)
        return Response(
            stream_with_context(relay_event_stream(upstream)),
            mimetype="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
        )

    @bp.route("/api/shared-maps/tiles/<tileset>/<int:z>/<int:x>/<int:y>", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def shared_map_tile_api(tileset, z, x, y):
        """A basemap tile from the map server, which fetches it from Azure Maps with its own identity."""
        if not TILESET_PATTERN.fullmatch(tileset or "") or not 0 <= z <= MAX_TILE_ZOOM:
            return _bad_request("That tile doesn't exist.")
        if not (0 <= x < 2 ** z and 0 <= y < 2 ** z):
            return _bad_request("That tile doesn't exist.")
        try:
            content, media_type = MapServerClient(require_shared_map_server_config()).tile(tileset, z, x, y)
        except SharedMapError as exc:
            if exc.status >= 500:
                log_event(
                    "[SHARED_MAPS] A shared map tile couldn't be loaded.",
                    extra={"error_code": exc.code},
                    level=logging.INFO,
                )
            # The viewer draws features on black when a tile is missing, so this stays a plain status.
            return Response(status=404 if exc.status < 500 else 502)
        return Response(content, mimetype=media_type, headers={"Cache-Control": "private, max-age=3600"})
