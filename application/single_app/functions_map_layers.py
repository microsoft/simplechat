# functions_map_layers.py
"""Imagery tiles for map layers: the short-lived token a browser asks with, and the picture it gets back.

The browser only ever asks SimpleChat for a tile, and sends a token and three numbers. The token is made
here, for one person and one layer, by a route that has already checked that the person may open the map.
It holds the layer's ids (``map_layer_contract``), so nothing the browser sends becomes part of an
address: the catalog client builds each request from checked ids and from presets kept on the server.

A tile is served while all of this holds: imagery layers are on, the token is current and was made for
this person, the tile is inside the layer, and the action that added the layer still exists, is on and
still reads that collection.

Limits are counted in this process, so they are approximate when SimpleChat runs several workers. Only
pictures fetched from a catalog count; one that is already here costs nothing.

A log record names the catalog, the collection and the outcome. It never holds a token, a place or a scene.
"""

import base64
import hashlib
import json
import logging
import math
import threading
import time
from collections import OrderedDict, deque
from io import BytesIO
from typing import Any, Callable, Dict, List, Optional, Tuple

from cryptography.fernet import Fernet, InvalidToken
from PIL import Image, UnidentifiedImageError

from config import SECRET_KEY
from functions_appinsights import log_event
from functions_global_actions import get_global_action
from functions_group_actions import get_group_action
from functions_personal_actions import get_personal_action
from functions_planetary_computer import CatalogClient, CatalogError
from map_layer_contract import (
    LAYER_FIELDS,
    MAX_LAYER_ZOOM,
    LayerContractError,
    normalize_layer,
    normalize_layer_bounds,
    normalize_layer_source,
)
from planetary_computer_settings import (
    PLANETARY_COMPUTER_PLUGIN_TYPE,
    get_catalog_source,
    normalize_allowed_collections,
    normalize_allowed_presets,
    planetary_computer_run_refusal,
    planetary_computer_scope_error,
)


MAP_LAYER_TILE_ROUTE = "/api/map-layers/tile"
TOKEN_VERSION = 1
TOKEN_SECONDS = 30 * 60
TOKEN_MAX_CHARACTERS = 3800
TILE_PIXELS = 256
TILE_MEDIA_TYPE = "image/webp"
MOSAIC_QUALITY = 85

ACTION_CACHE_SECONDS = 60
ACTION_CACHE_ENTRIES = 200
TILE_CACHE_SECONDS = 3600
TILE_CACHE_ENTRIES = 2000
TILE_CACHE_BYTES = 64 * 1024 * 1024
MAX_CONCURRENT_FETCHES = 8
FETCH_WAIT_SECONDS = 10
MAX_COUNTED_PEOPLE = 5000

# The catalog source types and the action's own names for its two catalogs.
CATALOG_OF_SOURCE = {"planetary_computer": "public_catalog", "geocatalog": "geocatalog"}

TILE_LIMIT_DEFAULTS = {
    "map_layer_tile_limit_per_user": 600,
    "map_layer_tile_limit_window_seconds": 300,
}
TILE_LIMIT_RANGES = {
    "map_layer_tile_limit_per_user": (10, 100000),
    "map_layer_tile_limit_window_seconds": (60, 86400),
}


class LayerTileError(Exception):
    """A tile that wasn't served. ``message`` is safe to show."""

    def __init__(self, status: int, code: str, message: str, *, retry_after: Optional[int] = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.retry_after = retry_after


def is_map_raster_layers_enabled(settings: Optional[Dict[str, Any]]) -> bool:
    return (settings or {}).get("enable_map_raster_layers") is True


def normalize_tile_limit(key: str, value: Any) -> int:
    """A saved limit as a whole number in its range, or its default when it isn't a number."""
    minimum, maximum = TILE_LIMIT_RANGES[key]
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return TILE_LIMIT_DEFAULTS[key]
    return max(minimum, min(maximum, number))


# --- Tokens ---------------------------------------------------------------------------------------


def _cipher() -> Fernet:
    # The label keeps these tokens and the basemap's tile tokens from being read as each other.
    secret = b"map-layer-tile:" + str(SECRET_KEY or "").encode("utf-8")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret).digest()))


def create_layer_tile_token(layer: Dict[str, Any], user_id: str, *, now: Optional[float] = None) -> str:
    """A token that lets one person load one layer's tiles for 30 minutes.

    Call it only after checking that the person may open what the layer is on. Raises
    ``LayerContractError`` when the layer breaks the contract.
    """
    if not user_id:
        raise ValueError("A layer token is made for a signed-in person.")
    checked = normalize_layer({name: layer[name] for name in LAYER_FIELDS if name in layer})
    payload = {
        "v": TOKEN_VERSION,
        "u": str(user_id),
        "s": checked["source"],
        "b": checked["bounds"],
        "z": [checked["min_zoom"], checked["max_zoom"]],
        "e": int((time.time() if now is None else now) + TOKEN_SECONDS),
    }
    return _cipher().encrypt(json.dumps(payload, separators=(",", ":")).encode("utf-8")).decode("ascii")


def read_layer_tile_token(token: Any, user_id: str, *, now: Optional[float] = None) -> Dict[str, Any]:
    """What a token allows, or a ``LayerTileError`` when it isn't this person's current token."""
    invalid = LayerTileError(403, "token_invalid", "This imagery link isn't valid. Open the map again.")
    text = str(token or "")
    if not text or len(text) > TOKEN_MAX_CHARACTERS or not user_id:
        raise invalid
    try:
        payload = json.loads(_cipher().decrypt(text.encode("utf-8")))
        if payload["v"] != TOKEN_VERSION or payload["u"] != str(user_id):
            raise invalid
        low, high = payload["z"]
        allowed = {
            "source": normalize_layer_source(payload["s"]),
            "bounds": normalize_layer_bounds(payload["b"]),
            "min_zoom": int(low),
            "max_zoom": int(high),
        }
        expires = int(payload["e"])
    except (InvalidToken, KeyError, TypeError, ValueError) as exc:
        raise invalid from exc
    if expires <= (time.time() if now is None else now):
        raise LayerTileError(401, "token_expired", "This imagery link has expired. Reload the map to continue.")
    return allowed


def add_tile_tokens(layers: Any, user_id: str, settings: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Layers for the browser, each with a token of its own. None gets one while imagery layers are off."""
    enabled = is_map_raster_layers_enabled(settings)
    shown = []
    for layer in layers if isinstance(layers, list) else []:
        if not isinstance(layer, dict):
            continue
        # A token is only ever one made here for this person.
        entry = {name: value for name, value in layer.items() if name != "tile_token"}
        if enabled:
            try:
                entry["tile_token"] = create_layer_tile_token(layer, user_id)
            except LayerContractError as exc:
                log_event(
                    "[MAP_LAYERS] A stored layer breaks the contract and gets no tiles.",
                    extra={"error_type": type(exc).__name__},
                    level=logging.WARNING,
                )
        shown.append(entry)
    return shown


# --- The action behind a layer --------------------------------------------------------------------


class _ActionCache:
    """The actions behind recent layers, so a screen of tiles reads each one once a minute and not once a tile."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: "OrderedDict[Tuple[str, str, str], Tuple[float, Optional[Dict[str, Any]]]]" = OrderedDict()

    def get(self, key: Tuple[str, str, str], load: Callable[[], Optional[Dict[str, Any]]]) -> Optional[Dict[str, Any]]:
        with self._lock:
            entry = self._entries.get(key)
            if entry and entry[0] > self._clock():
                return entry[1]
        action = load()
        with self._lock:
            self._entries[key] = (self._clock() + ACTION_CACHE_SECONDS, action)
            self._entries.move_to_end(key)
            while len(self._entries) > ACTION_CACHE_ENTRIES:
                self._entries.popitem(last=False)
        return action

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


def _load_action(source: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    action_id, scope, owner = source["action_id"], source["action_scope"], source.get("action_owner_id")
    if scope == "global":
        action = get_global_action(action_id)
    elif scope == "group":
        action = get_group_action(owner, action_id)
    else:
        action = get_personal_action(owner, action_id)
    # The group and personal readers also find an action by name. A layer names one exact action.
    return action if isinstance(action, dict) and action.get("id") == action_id else None


_ACTIONS = _ActionCache()


def layer_action(source: Dict[str, Any], settings: Dict[str, Any]) -> Dict[str, Any]:
    """The action a layer came from, while it may still be read. Otherwise a ``LayerTileError``."""
    key = (source["action_scope"], source.get("action_owner_id") or "", source["action_id"])
    action = _ACTIONS.get(key, lambda: _load_action(source))
    gone = LayerTileError(404, "layer_unavailable", "This imagery is no longer available.")
    if (
        action is None
        or str(action.get("type") or "").strip().lower() != PLANETARY_COMPUTER_PLUGIN_TYPE
        or action.get("is_enabled", True) is not True
        or planetary_computer_run_refusal(action, settings)
        or planetary_computer_scope_error(action, source["action_scope"])
        or get_catalog_source(action) != CATALOG_OF_SOURCE[source["type"]]
    ):
        raise gone
    fields = action.get("additionalFields") if isinstance(action.get("additionalFields"), dict) else {}
    try:
        collections = normalize_allowed_collections(fields.get("allowed_collections"))
        presets = normalize_allowed_presets(fields.get("allowed_presets"))
    except ValueError as exc:
        raise gone from exc
    if (collections and source["collection"] not in collections) or (presets and source["render"] not in presets):
        raise gone
    return action


# --- Limits and the tile cache --------------------------------------------------------------------


class TileLimiter:
    """How many pictures one person had fetched in the last few minutes, in this process."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._fetches: "OrderedDict[str, deque]" = OrderedDict()

    def count(self, user_id: str, settings: Dict[str, Any]) -> None:
        limit = normalize_tile_limit("map_layer_tile_limit_per_user", settings.get("map_layer_tile_limit_per_user"))
        window = normalize_tile_limit(
            "map_layer_tile_limit_window_seconds", settings.get("map_layer_tile_limit_window_seconds"),
        )
        now = self._clock()
        with self._lock:
            times = self._fetches.setdefault(user_id, deque())
            self._fetches.move_to_end(user_id)
            while times and times[0] <= now - window:
                times.popleft()
            if len(times) >= limit:
                raise LayerTileError(
                    429, "too_many_tiles", "You've loaded a lot of imagery. Wait a moment, then try again.",
                    retry_after=max(1, int(times[0] + window - now) + 1),
                )
            times.append(now)
            while len(self._fetches) > MAX_COUNTED_PEOPLE:
                self._fetches.popitem(last=False)


class TileCache:
    """Recent tiles, the oldest dropped first, bounded in number, size and age. An empty tile is ``b""``."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: "OrderedDict[str, Tuple[float, bytes]]" = OrderedDict()
        self._bytes = 0

    def _drop(self, key: str) -> None:
        self._bytes -= len(self._entries.pop(key)[1])

    def get(self, key: str) -> Optional[bytes]:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if entry[0] <= self._clock():
                self._drop(key)
                return None
            self._entries.move_to_end(key)
            return entry[1]

    def put(self, key: str, content: bytes) -> None:
        with self._lock:
            if key in self._entries:
                self._drop(key)
            self._entries[key] = (self._clock() + TILE_CACHE_SECONDS, content)
            self._bytes += len(content)
            while len(self._entries) > TILE_CACHE_ENTRIES or self._bytes > TILE_CACHE_BYTES:
                self._drop(next(iter(self._entries)))


# --- Tiles ----------------------------------------------------------------------------------------


def _empty_tile() -> bytes:
    output = BytesIO()
    Image.new("RGBA", (TILE_PIXELS, TILE_PIXELS), (0, 0, 0, 0)).save(output, "WEBP", lossless=True)
    return output.getvalue()


EMPTY_TILE = _empty_tile()


def _picture(content: bytes) -> Image.Image:
    """The catalog's reply as a tile-sized picture. Its bytes decide what it is, not its content type."""
    try:
        with Image.open(BytesIO(content), formats=("WEBP",)) as opened:
            if opened.size != (TILE_PIXELS, TILE_PIXELS):
                raise ValueError("unexpected size")
            return opened.convert("RGBA")
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        raise LayerTileError(502, "tile_unreadable", "The imagery catalog sent something that isn't a picture.") from exc


def tile_bounds(z: int, x: int, y: int) -> Tuple[float, float, float, float]:
    """A Web Mercator tile's west, south, east and north in degrees."""
    count = 2 ** z

    def latitude(row: int) -> float:
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * row / count))))

    return x / count * 360 - 180, latitude(y + 1), (x + 1) / count * 360 - 180, latitude(y)


def _intersects(tile: Tuple[float, float, float, float], bounds: List[float]) -> bool:
    return tile[0] < bounds[2] and tile[2] > bounds[0] and tile[1] < bounds[3] and tile[3] > bounds[1]


class LayerTiles:
    """Serves tiles for this process: its cache, its counts and how many fetches run at once."""

    def __init__(
        self, *, client_factory: Callable[[Dict[str, Any]], Any] = CatalogClient,
        limiter: Optional[TileLimiter] = None, cache: Optional[TileCache] = None,
        max_fetches: int = MAX_CONCURRENT_FETCHES, wait_seconds: float = FETCH_WAIT_SECONDS,
    ):
        self._client_factory = client_factory
        self._limiter = limiter or TileLimiter()
        self._cache = cache or TileCache()
        self._slots = threading.BoundedSemaphore(max_fetches)
        self._wait_seconds = wait_seconds

    def tile(self, token: Any, user_id: str, settings: Dict[str, Any], z: int, x: int, y: int) -> bytes:
        """The tile as an image, transparent where the layer has no picture."""
        if not is_map_raster_layers_enabled(settings):
            raise LayerTileError(404, "layers_off", "Imagery layers are turned off.")
        layer = read_layer_tile_token(token, user_id)
        if not 0 <= z <= MAX_LAYER_ZOOM or not (0 <= x < 2 ** z and 0 <= y < 2 ** z):
            raise LayerTileError(400, "invalid_tile", "That tile doesn't exist.")
        source = layer["source"]
        # Checked before anything is served, so turning an action off also stops tiles that are cached.
        action = layer_action(source, settings)
        if not layer["min_zoom"] <= z <= layer["max_zoom"] or not _intersects(tile_bounds(z, x, y), layer["bounds"]):
            return EMPTY_TILE
        try:
            client = self._client_factory(action)
            items = source.get("items") or [source["item"]]
            if len(items) == 1:
                return self._scene(client, action, source, items[0], user_id, settings, z, x, y) or EMPTY_TILE
            return self._mosaic(client, action, source, items, user_id, settings, z, x, y)
        except CatalogError as exc:
            if exc.error_type == "rate_limited":
                raise LayerTileError(
                    503, "catalog_busy", "The imagery catalog is busy. Try again in a minute.", retry_after=60,
                ) from exc
            if exc.error_type == "unsupported_view":
                raise LayerTileError(404, "layer_unavailable", exc.message) from exc
            raise LayerTileError(502, "catalog_failed", "The imagery catalog couldn't draw this tile.") from exc

    @staticmethod
    def _key(action: Dict[str, Any], source: Dict[str, Any], what: List[str], z: int, x: int, y: int) -> str:
        # The catalog's address is part of the key, so an action pointed elsewhere starts afresh.
        parts = [source["type"], action.get("endpoint") or "", source["collection"], source["render"], what, z, x, y]
        return hashlib.sha256(json.dumps(parts).encode("utf-8")).hexdigest()

    def _scene(
        self, client: Any, action: Dict[str, Any], source: Dict[str, Any], item: str, user_id: str,
        settings: Dict[str, Any], z: int, x: int, y: int,
    ) -> Optional[bytes]:
        """One scene's tile, or None where it has no picture."""
        key = self._key(action, source, [item], z, x, y)
        cached = self._cache.get(key)
        if cached is not None:
            return cached or None
        self._limiter.count(user_id, settings)
        if not self._slots.acquire(timeout=self._wait_seconds):
            raise LayerTileError(503, "tiles_busy", "Too much imagery is loading. Try again shortly.", retry_after=5)
        try:
            content = client.scene_tile(source["collection"], item, source["render"], z, x, y)
        finally:
            self._slots.release()
        if content is not None:
            _picture(content)
        self._cache.put(key, content or b"")
        return content

    def _mosaic(
        self, client: Any, action: Dict[str, Any], source: Dict[str, Any], items: List[str], user_id: str,
        settings: Dict[str, Any], z: int, x: int, y: int,
    ) -> bytes:
        """Several scenes as one tile, the first on top.

        SimpleChat combines the scenes itself. The catalogs can do it too, but only after saving a
        search on the service, and drawing a map shouldn't write anything there.
        """
        key = self._key(action, source, items, z, x, y)
        cached = self._cache.get(key)
        if cached is not None:
            return cached or EMPTY_TILE
        canvas = None
        for item in items:
            content = self._scene(client, action, source, item, user_id, settings, z, x, y)
            if content is None:
                continue
            below = _picture(content)
            canvas = below if canvas is None else Image.alpha_composite(below, canvas)
            if canvas.getchannel("A").getextrema()[0] == 255:
                break
        if canvas is None:
            self._cache.put(key, b"")
            return EMPTY_TILE
        output = BytesIO()
        canvas.save(output, "WEBP", quality=MOSAIC_QUALITY)
        self._cache.put(key, output.getvalue())
        return output.getvalue()


LAYER_TILES = LayerTiles()
