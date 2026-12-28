# route_backend_shared_maps.py
"""Routes for shared maps: the maps linked to a conversation, a map's snapshot, its download as a file, its
changes, their events and its tiles, going back to an earlier version, and Ask AI on a map.

The browser only ever talks to SimpleChat. A map is opened through a conversation the signed-in person
can open, or through the map's record in Documents. ``functions_map_artifacts.resolve_map_access``
checks either one and works out the scope from what is stored, and the route proxies the read to the
map server with SimpleChat's identity. The map server then refuses a map outside that scope, so a map
ID alone opens nothing. Agents write to maps through the Azure Maps action. Three routes here write:
restore and undo put back what a map already held (``functions_map_history``), and assist makes the
changes a person described (``functions_map_assist``). Duplicating a map is in ``route_backend_map_artifacts``.
"""

import logging
import re

from flask import Response, jsonify, request, stream_with_context

from functions_appinsights import log_event
from functions_assist_submissions import SubmissionIdError, normalize_submission_id
from functions_authentication import get_current_user_id, get_current_user_info, login_required, user_required
from functions_azure_maps_services import LocationLookupError
from functions_block_revision_assist import BlockAssistError
from functions_map_artifacts import (
    MapAccess,
    list_attached_maps,
    note_map_shown,
    resolve_map_access,
)
from functions_map_assist import ask_about_map, may_ask
from functions_map_history import may_restore, restore_map_version, undo_map_change
from functions_map_layer_access import visible_changes, visible_rewind, without_hidden_layers
from functions_map_layers import add_tile_tokens
from functions_model_connection_requests import MODEL_UNAVAILABLE_MESSAGE, read_model_selection
from functions_settings import get_settings
from functions_shared_maps import (
    EXPORT_MEDIA_TYPES,
    MAP_ID_PATTERN,
    TILESET_PATTERN,
    MapServerClient,
    SharedMapError,
    get_shared_map_server_config,
    relay_event_stream,
    require_shared_map_server_config,
    resolve_map_actor,
)
from swagger_wrapper import get_auth_security, swagger_route


CONVERSATION_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:@-]{1,128}$")
DOCUMENT_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
WORKSPACE_PATTERN = re.compile(r"^(personal|group:[A-Za-z0-9._-]{1,128})$")
PHASES_PATTERN = re.compile(r"^(P\d{1,3})(,P\d{1,3}){0,49}$")
MAX_TILE_ZOOM = 22
MAX_CHANGES_PAGE = 500
MAX_VERSION = 10_000_000
# What a person reads when Ask AI fails. The error's own text stays in the log.
ASSIST_FAILURES = {
    "invalid_request": "Say what you want to know or change.",
    "model_unavailable": MODEL_UNAVAILABLE_MESSAGE,
    "reply_truncated": "The answer was too long to finish. Try asking for less at once.",
}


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


def _requested_access(map_id: str, *, display_name: str = "") -> MapAccess:
    """How the signed-in person may open the map: through the document or the conversation in the query."""
    _require_map_id(map_id)
    document_id = str(request.args.get("document_id") or "").strip()
    if document_id:
        workspace = str(request.args.get("workspace") or "").strip()
        if not DOCUMENT_ID_PATTERN.fullmatch(document_id) or (workspace and not WORKSPACE_PATTERN.fullmatch(workspace)):
            raise SharedMapError(400, "invalid_request", "A valid document_id and workspace are required.")
        return resolve_map_access(
            get_current_user_id(), map_id, document_id=document_id, workspace=workspace, display_name=display_name,
        )
    conversation_id = str(request.args.get("conversation_id") or "")
    if not CONVERSATION_ID_PATTERN.fullmatch(conversation_id):
        raise SharedMapError(400, "invalid_request", "A valid conversation_id or document_id is required.")
    return resolve_map_access(get_current_user_id(), map_id, conversation_id=conversation_id, display_name=display_name)


def _person_name() -> str:
    """The name the change log keeps for a change this person makes."""
    return str((get_current_user_info() or {}).get("displayName") or "")


def _body_version(body, name: str) -> int:
    value = body.get(name) if isinstance(body, dict) else None
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_VERSION:
        raise SharedMapError(400, "invalid_request", f"{name} must be a version of the map.")
    return value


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
            client = MapServerClient(config)
            items = (client.list_maps(actor, conversation_id) or {}).get("items") or []
            linked = {item.get("map_id") for item in items}
            items.extend(item for item in list_attached_maps(client, actor) if item["map_id"] not in linked)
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
            access = _requested_access(map_id)
            phases = str(request.args.get("phases") or "").strip()
            if phases and not PHASES_PATTERN.fullmatch(phases):
                return _bad_request("phases must be phase IDs such as P1,P2.")
            requested_version = _optional_int("as_of_version", 1, 10_000_000)
            client = MapServerClient(config)
            snapshot = client.snapshot(
                access.actor, map_id, as_of_version=access.version_to_show(requested_version), phases=phases,
            )
            if access.live:
                note_map_shown(access, map_id, int(snapshot.get("version") or 1))
            else:
                # What happened after the last version shown here isn't this person's to see.
                snapshot.update({"title": access.frozen_title, "version": access.pinned_version, "summary": ""})
            snapshot = without_hidden_layers(snapshot, get_current_user_id())
            # Access is checked above, for every way in, so this is where the person gets their tile tokens.
            snapshot["layers"] = add_tile_tokens(snapshot.get("layers"), get_current_user_id(), get_settings())
            snapshot["access"] = {
                **access.public_view(),
                "can_restore": not snapshot.get("archived") and may_restore(access, client, get_settings()),
                "can_ask": not snapshot.get("archived") and may_ask(access, client, get_settings()),
            }
            return jsonify(snapshot), 200
        except SharedMapError as exc:
            return _error(exc)

    @bp.route("/api/shared-maps/<map_id>/export", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def shared_map_export_api(map_id):
        """The map's places, routes and areas as a GeoJSON or KML file, at a version and for chosen phases."""
        file_format = str(request.args.get("format") or "").strip().lower()
        if file_format not in EXPORT_MEDIA_TYPES:
            return _bad_request("format must be geojson or kml.")
        phases = str(request.args.get("phases") or "").strip()
        if phases and not PHASES_PATTERN.fullmatch(phases):
            return _bad_request("phases must be phase IDs such as P1,P2.")
        try:
            config = require_shared_map_server_config()
            access = _requested_access(map_id)
            file_name, content = MapServerClient(config).export(
                access.actor, map_id, file_format,
                # A reader whose access ended gets no later version, and no later title.
                as_of_version=access.version_to_show(_optional_int("as_of_version", 1, 10_000_000)),
                phases=phases,
                include_retracted=request.args.get("include_retracted") == "true",
                title="" if access.live else access.frozen_title,
            )
        except SharedMapError as exc:
            return _error(exc)
        return Response(content, mimetype=EXPORT_MEDIA_TYPES[file_format], headers={
            "Content-Disposition": f'attachment; filename="{file_name}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        })

    @bp.route("/api/shared-maps/<map_id>/changes", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def shared_map_changes_api(map_id):
        try:
            config = require_shared_map_server_config()
            access = _requested_access(map_id)
            since_version = _optional_int("since_version", 0, 10_000_000) or 0
            limit = _optional_int("limit", 1, MAX_CHANGES_PAGE) or 100
            client = MapServerClient(config)
            changes = client.list_changes(access.actor, map_id, since_version=since_version, limit=limit)
            if not access.live:
                shown = [item for item in changes.get("items") or [] if item.get("version", 0) <= access.pinned_version]
                changes = {**changes, "items": shown, "version": access.pinned_version}
            return jsonify({**changes, "items": visible_changes(client, access.actor, map_id, changes.get("items") or [])}), 200
        except SharedMapError as exc:
            return _error(exc)

    @bp.route("/api/shared-maps/<map_id>/restore", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def shared_map_restore_api(map_id):
        """Put the map back to ``to_version``. ``seen_version`` is the newest version the person was shown.

        A large restore answers status "in_progress"; the same request again carries on with it.
        """
        try:
            client = MapServerClient(require_shared_map_server_config())
            access = _requested_access(map_id, display_name=_person_name())
            body = request.get_json(silent=True)
            result = restore_map_version(
                client, access, map_id, _body_version(body, "to_version"), _body_version(body, "seen_version"), get_settings(),
            )
            return jsonify(visible_rewind(client, access.actor, map_id, result)), 200
        except SharedMapError as exc:
            return _error(exc)

    @bp.route("/api/shared-maps/<map_id>/changes/<change_id>/undo", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def shared_map_undo_api(map_id, change_id):
        """Take back one change, except where a later change touched the same thing."""
        try:
            client = MapServerClient(require_shared_map_server_config())
            access = _requested_access(map_id, display_name=_person_name())
            result = undo_map_change(client, access, map_id, change_id, get_settings())
            return jsonify(visible_rewind(client, access.actor, map_id, result)), 200
        except SharedMapError as exc:
            return _error(exc)

    @bp.route("/api/shared-maps/<map_id>/assist", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def shared_map_assist_api(map_id):
        """Answer a question about the map or make the change the person described, as that person.

        Nothing is written to the conversation. A request sent again with the same ``submission_id`` never makes
        its change twice.
        """
        try:
            client = MapServerClient(require_shared_map_server_config())
            access = _requested_access(map_id, display_name=_person_name())
            body = request.get_json(silent=True)
            answer = ask_about_map(
                client, access, map_id, body, get_settings(),
                request_id=normalize_submission_id((body or {}).get("submission_id") if isinstance(body, dict) else None) or "",
                model_selection=read_model_selection(body),
            )
            return jsonify(answer), 200
        except SubmissionIdError:
            return _bad_request("submission_id is not valid.")
        except BlockAssistError as exc:
            log_event("[MAP_ASK_AI] The model request failed.", extra=exc.log_fields(), level=logging.WARNING)
            message = ASSIST_FAILURES.get(exc.code, "The map assistant couldn't answer. Try again.")
            return jsonify({"error": message, "error_code": exc.code}), exc.http_status
        except LocationLookupError as exc:
            return jsonify({"error": exc.message, "error_code": exc.code}), 502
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
            access = _requested_access(map_id)
            if not access.live:
                # Nothing more will come, and 204 tells the browser not to reconnect.
                return Response(status=204)
            upstream = MapServerClient(config).open_events(
                access.actor,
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
