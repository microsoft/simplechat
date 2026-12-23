# route_backend_map_layers.py
"""The one route that serves imagery tiles, for every map that shows imagery layers.

The browser sends a token and three numbers. ``functions_map_layers`` checks them, reads the picture from
the catalog and explains the rules a tile is served under. Whoever makes a token has already checked that
the person may open the map, so this route reads no conversation, document or map.
"""

import logging

from flask import Response, jsonify, request

from functions_appinsights import log_event
from functions_authentication import get_current_user_id, login_required, user_required
from functions_map_layers import LAYER_TILES, MAP_LAYER_TILE_ROUTE, TILE_MEDIA_TYPE, LayerTileError
from functions_settings import get_settings
from swagger_wrapper import get_auth_security, swagger_route


MAX_TILE_DIGITS = 8


def _tile_number(name: str) -> int:
    raw = str(request.args.get(name) or "")
    if not raw.isascii() or not raw.isdigit() or len(raw) > MAX_TILE_DIGITS:
        raise LayerTileError(400, "invalid_tile", "That tile doesn't exist.")
    return int(raw)


def register_route_backend_map_layers(bp):
    @bp.route(MAP_LAYER_TILE_ROUTE, methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def map_layer_tile_api():
        """One tile of an imagery layer. Answers 401 token_expired when the map should be read again."""
        try:
            content = LAYER_TILES.tile(
                request.args.get("token"), get_current_user_id(), get_settings(),
                _tile_number("z"), _tile_number("x"), _tile_number("y"),
            )
        except LayerTileError as exc:
            if exc.status >= 500:
                log_event("[MAP_LAYERS] An imagery tile wasn't served.", extra={"error_code": exc.code}, level=logging.INFO)
            response = jsonify({"error": exc.message, "error_code": exc.code})
            response.status_code = exc.status
            response.headers["Cache-Control"] = "no-store"
            if exc.retry_after:
                response.headers["Retry-After"] = str(exc.retry_after)
            return response
        return Response(content, mimetype=TILE_MEDIA_TYPE, headers={
            "Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff",
        })
