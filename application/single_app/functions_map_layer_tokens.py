# functions_map_layer_tokens.py
"""The short-lived token a browser loads one map layer's tiles or features with.

A token is encrypted, made for one person and one layer, and holds the layer's ids, never an address.
A route or function makes one only after it has checked that the person may see what the layer is on.
``functions_map_layers`` serves the tiles, and ``functions_map_data_layers`` the features of a data layer.
"""

import base64
import hashlib
import json
import time
from typing import Any, Dict, Optional

from cryptography.fernet import Fernet, InvalidToken

from config import SECRET_KEY
from map_layer_contract import (
    LAYER_FIELDS,
    RASTER_KIND,
    VECTOR_KIND,
    is_vector_source,
    normalize_layer,
    normalize_layer_bounds,
    normalize_layer_source,
    normalize_vector_source,
)


TOKEN_VERSION = 1
TOKEN_SECONDS = 30 * 60
TOKEN_MAX_CHARACTERS = 3800


class LayerTileError(Exception):
    """A tile, or a data layer's features, that weren't served. ``message`` is safe to show."""

    def __init__(self, status: int, code: str, message: str, *, retry_after: Optional[int] = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.retry_after = retry_after


def _cipher() -> Fernet:
    # The label keeps these tokens and the basemap's tile tokens from being read as each other.
    secret = b"map-layer-tile:" + str(SECRET_KEY or "").encode("utf-8")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret).digest()))


def create_layer_tile_token(layer: Dict[str, Any], user_id: str, *, now: Optional[float] = None) -> str:
    """A token that lets one person load one layer's tiles or features for 30 minutes.

    Call it only after checking that the person may open what the layer is on. Raises
    ``LayerContractError`` when the layer breaks the contract.
    """
    if not user_id:
        raise ValueError("A layer token is made for a signed-in person.")
    checked = normalize_layer({name: layer[name] for name in LAYER_FIELDS if name in layer})
    if checked["kind"] == VECTOR_KIND:
        color_by = checked["style"]["color_by"]
        names = [color_by["property"] if color_by else None, checked["label_property"]]
        checked = {**checked, "properties": list(dict.fromkeys(name for name in names if name))}
    return _seal(checked, user_id, now)


def _seal(allowed: Dict[str, Any], user_id: str, now: Optional[float]) -> str:
    payload = {
        "v": TOKEN_VERSION,
        "u": str(user_id),
        "s": allowed["source"],
        "b": allowed["bounds"],
        # What a data layer is colored and labeled by is sent with its features, however many properties they have.
        **(
            {"p": allowed["properties"]} if is_vector_source(allowed["source"])
            else {"z": [allowed["min_zoom"], allowed["max_zoom"]]}
        ),
        "e": int((time.time() if now is None else now) + TOKEN_SECONDS),
    }
    return _cipher().encrypt(json.dumps(payload, separators=(",", ":")).encode("utf-8")).decode("ascii")


def _open(token: Any) -> Dict[str, Any]:
    invalid = LayerTileError(403, "token_invalid", "This map layer's link isn't valid. Open the map again.")
    text = str(token or "")
    if not text or len(text) > TOKEN_MAX_CHARACTERS:
        raise invalid
    try:
        payload = json.loads(_cipher().decrypt(text.encode("utf-8")))
        if payload["v"] != TOKEN_VERSION:
            raise invalid
        shared = {
            "user_id": payload["u"], "expires": int(payload["e"]), "bounds": normalize_layer_bounds(payload["b"]),
        }
        if is_vector_source(payload["s"]):
            names = [str(name) for name in payload["p"]]
            return {**shared, "kind": VECTOR_KIND, "source": normalize_vector_source(payload["s"]), "properties": names}
        low, high = payload["z"]
        return {
            **shared,
            "kind": RASTER_KIND,
            "source": normalize_layer_source(payload["s"]),
            "min_zoom": int(low),
            "max_zoom": int(high),
        }
    except (InvalidToken, KeyError, TypeError, ValueError) as exc:
        raise invalid from exc


def read_layer_tile_token(token: Any, user_id: str, *, now: Optional[float] = None) -> Dict[str, Any]:
    """What a token allows, or a ``LayerTileError`` when it isn't this person's current token."""
    allowed = _open(token)
    if not user_id or allowed.pop("user_id") != str(user_id):
        raise LayerTileError(403, "token_invalid", "This map layer's link isn't valid. Open the map again.")
    if allowed.pop("expires") <= (time.time() if now is None else now):
        raise LayerTileError(401, "token_expired", "This map layer's link has expired. Reload the map to continue.")
    return allowed


def renew_layer_tile_token(token: Any, user_id: str) -> Optional[str]:
    """A new token for the person reading a saved map, made from the one saved with it.

    The saved token may have expired or been made for someone else. It proves that this server put the layer
    on that map, which the rest of a saved message doesn't. Call it only after checking that the person may
    read the message. None when the token isn't one of ours.
    """
    try:
        return _seal(_open(token), user_id, None) if user_id else None
    except LayerTileError:
        return None
