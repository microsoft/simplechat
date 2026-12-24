# route_backend_map_layers.py
"""The routes that serve map layers: imagery tiles, and the features of a data layer.

The browser sends a token with three numbers, or with the box it is looking at. ``functions_map_layers`` reads a
picture from the catalog, ``functions_map_data_layers`` reads features from an uploaded file, and each explains
the rules it serves under. Whoever makes a token has already checked that the person may open the map, so these
routes read no conversation or map.
"""

import json
import logging

from flask import Response, jsonify, request

from functions_appinsights import log_event
from functions_authentication import get_current_user_id, login_required, user_required
from functions_map_data_layers import layer_features, parse_box
from functions_map_layers import LAYER_TILES, TILE_MEDIA_TYPE, LayerTileError
from functions_settings import get_settings
from swagger_wrapper import get_auth_security, swagger_route


MAX_TILE_DIGITS = 8


def _tile_number(name: str) -> int:
    raw = str(request.args.get(name) or "")
    if not raw.isascii() or not raw.isdigit() or len(raw) > MAX_TILE_DIGITS:
        raise LayerTileError(400, "invalid_tile", "That tile doesn't exist.")
    return int(raw)


def _refused(exc: LayerTileError, requested: str):
    if exc.status >= 500:
        log_event(
            "[MAP_LAYERS] A layer request wasn't served.",
            extra={"requested": requested, "error_code": exc.code},
            level=logging.INFO,
        )
    response = jsonify({"error": exc.message, "error_code": exc.code})
    response.status_code = exc.status
    response.headers["Cache-Control"] = "no-store"
    if exc.retry_after:
        response.headers["Retry-After"] = str(exc.retry_after)
    return response


def register_route_backend_map_layers(bp):
    @bp.route("/api/map-layers/tile", methods=["GET"])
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
            return _refused(exc, "imagery_tile")
        return Response(content, mimetype=TILE_MEDIA_TYPE, headers={
            "Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff",
        })

    @bp.route("/api/map-layers/features", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def map_layer_features_api():
        """A data layer's features as GeoJSON. ``bbox`` is needed only when the layer is too large to send whole."""
        try:
            features = layer_features(
                request.args.get("token"), get_current_user_id(), get_settings(), parse_box(request.args.get("bbox")),
            )
        except LayerTileError as exc:
            return _refused(exc, "data_layer_features")
        content = json.dumps(features, ensure_ascii=False, separators=(",", ":"))
        return Response(content, mimetype="application/geo+json", headers={
            "Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff",
        })
