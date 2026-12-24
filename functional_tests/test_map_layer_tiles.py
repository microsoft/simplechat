#!/usr/bin/env python3
# test_map_layer_tiles.py
"""
Functional test for the imagery tile route's tokens, checks, limits and pictures.
Version: 1.0.417
Implemented in: 1.0.417

This test ensures that a tile token works only for the person and layer it was made for and only for 30
minutes, that a tile is refused once the action behind it is gone, off or no longer reads the collection,
that nothing a browser sends becomes part of a catalog address, that tiles outside a layer cost nothing,
that several scenes are combined without writing to the catalog, that only pictures are passed on, and
that the limit, the cache and the number of fetches at once are bounded.
"""

import ast
import importlib
import json
import sys
import threading
import time
import types
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(ROOT / "functional_tests"))

from test_support.raster_layer_stub import raster_layers_stub  # noqa: E402

CASES = json.loads((ROOT / "functional_tests" / "test_support" / "map_layer_contract_cases.json").read_text(encoding="utf-8"))
SCENE = CASES["accepted"][0]["layer"]
MOSAIC = CASES["accepted"][1]["layer"]
ON = {"enable_map_raster_layers": True, "enable_planetary_computer_action": True}
GEO_HOST = "https://name.id.region.geocatalog.spatio.azure.com"
RED, BLUE, CLEAR = (200, 0, 0, 255), (0, 0, 200, 255), (0, 0, 0, 0)


def picture(color=RED, *, form="WEBP", size=256, right=None):
    image = Image.new("RGBA", (size, size), color)
    if right is not None:
        image.paste(right, (size // 2, 0, size, size))
    output = BytesIO()
    (image.convert("RGB") if form == "JPEG" else image).save(output, form, **({"lossless": True} if form == "WEBP" else {}))
    return output.getvalue()


def pixels(content):
    image = Image.open(BytesIO(content)).convert("RGBA")
    return image.getpixel((10, 128)), image.getpixel((245, 128))


def near(actual, expected):
    if expected[3] == 0:
        return actual[3] == 0
    return all(abs(left - right) < 12 for left, right in zip(actual, expected))


class Reply:
    def __init__(self, content, status=200):
        self.status_code, self._content = status, content

    def iter_content(self, chunk_size):
        yield self._content

    def close(self):
        pass


class Catalog:
    """Stands in for the outbound session and keeps every request."""

    def __init__(self):
        self.calls, self.tiles, self.options = [], {}, []

    def __call__(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def request(self, method, url, **kwargs):
        self.calls.append(SimpleNamespace(method=method, url=url, **kwargs))
        if url.endswith("/render-options"):
            return Reply(json.dumps(self.options).encode())
        item = url.split("/items/")[1].split("/")[0]
        reply = self.tiles.get(item, picture())
        return reply if isinstance(reply, Reply) else Reply(reply)


@pytest.fixture
def world(monkeypatch):
    actions, reads = {}, []

    def reader(scope):
        def read(*ids):
            reads.append((scope, *ids))
            return actions.get((scope, *ids))
        return read

    stubs = {
        "config": {"SECRET_KEY": "functional-test-secret"},
        "functions_global_actions": {"get_global_action": reader("global")},
        "functions_group_actions": {"get_group_action": reader("group")},
        "functions_personal_actions": {"get_personal_action": reader("personal")},
    }
    for name, values in stubs.items():
        module = types.ModuleType(name)
        module.__dict__.update(values)
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setitem(sys.modules, "functions_raster_layers", raster_layers_stub())
    logs = []
    catalog_module = importlib.import_module("functions_planetary_computer")
    monkeypatch.setattr(catalog_module, "log_event", lambda message, **kwargs: logs.append((message, kwargs)))
    monkeypatch.delitem(sys.modules, "functions_map_layers", raising=False)
    module = importlib.import_module("functions_map_layers")
    monkeypatch.setattr(module, "log_event", lambda message, **kwargs: logs.append((message, kwargs)))
    server = Catalog()
    tokens = catalog_module.TokenSource(SimpleNamespace(
        get_token=lambda scope: SimpleNamespace(token="catalog-token", expires_on=time.time() + 3600),
    ))
    cache = catalog_module.CatalogCache()

    def client(manifest):
        return catalog_module.CatalogClient(manifest, tokens=tokens, cache=cache, session_factory=server)

    def tiles(**options):
        return module.LayerTiles(client_factory=client, **options)

    source = SCENE["source"]
    actions[("global", source["action_id"])] = {
        "id": source["action_id"], "type": "planetary_computer", "additionalFields": {"catalog_source": "public_catalog"},
    }
    yield SimpleNamespace(module=module, server=server, actions=actions, reads=reads, logs=logs, tiles=tiles,
                          action=actions[("global", source["action_id"])])
    sys.modules.pop("functions_map_layers", None)


def tile_at(module, layer, zoom=None):
    """A tile in the middle of a layer."""
    zoom = layer["min_zoom"] if zoom is None else zoom
    west, south, east, north = layer["bounds"]
    lon, lat = (west + east) / 2, (south + north) / 2
    for x in range(2 ** zoom):
        left, _, right, _ = module.tile_bounds(zoom, x, 0)
        if left <= lon < right:
            break
    for y in range(2 ** zoom):
        _, bottom, _, top = module.tile_bounds(zoom, x, y)
        if bottom <= lat < top:
            return zoom, x, y
    raise AssertionError("no tile")


def refused(world, call, status, code):
    with pytest.raises(world.module.LayerTileError) as raised:
        call()
    assert (raised.value.status, raised.value.code) == (status, code)
    return raised.value


def test_a_token_belongs_to_one_person_and_expires(world):
    module = world.module
    token = module.create_layer_tile_token(SCENE, "user-1", now=1000)
    allowed = module.read_layer_tile_token(token, "user-1", now=1000 + 1799)
    assert allowed["source"] == SCENE["source"] and allowed["bounds"] == SCENE["bounds"]
    refused(world, lambda: module.read_layer_tile_token(token, "user-1", now=1000 + 1800), 401, "token_expired")
    for bad, person in ((token, "user-2"), (token, ""), (token[:-4] + "AAAA", "user-1"), ("", "user-1"), ("é", "user-1"), ("x" * 5000, "user-1")):
        refused(world, lambda: module.read_layer_tile_token(bad, person, now=1000), 403, "token_invalid")


def test_a_basemap_token_is_not_a_layer_token(world):
    # The basemap's tile tokens use the same secret without the label.
    import base64
    import hashlib
    from cryptography.fernet import Fernet

    basemap = Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"functional-test-secret").digest()))
    refused(world, lambda: world.module.read_layer_tile_token(basemap.encrypt(b"{}").decode(), "user-1"), 403, "token_invalid")


def test_the_longest_token_fits_in_an_address(world):
    source = {**MOSAIC["source"], "items": [f"{index:03d}" + "a" * 125 for index in range(10)], "collection": "c" * 128}
    token = world.module.create_layer_tile_token({**MOSAIC, "source": source}, "u" * 64)
    assert len(token) <= importlib.import_module("functions_map_layer_tokens").TOKEN_MAX_CHARACTERS
    assert world.module.read_layer_tile_token(token, "u" * 64)["source"]["items"] == source["items"]


def test_layers_get_tokens_only_while_the_switch_is_on(world):
    stored = {"id": "L-0001", **SCENE, "tile_token": "from-somewhere-else"}
    shown = world.module.add_tile_tokens([stored, "junk", {"id": "L-0002", "title": "broken"}], "user-1", ON)
    assert [layer["id"] for layer in shown] == ["L-0001", "L-0002"]
    assert world.module.read_layer_tile_token(shown[0]["tile_token"], "user-1")["source"] == SCENE["source"]
    assert "tile_token" not in shown[1] and stored["tile_token"] == "from-somewhere-else"
    for settings in ({}, None, {"enable_map_raster_layers": "true"}):
        assert "tile_token" not in world.module.add_tile_tokens([stored], "user-1", settings)[0]
    assert world.module.add_tile_tokens(None, "user-1", ON) == []


def test_a_tile_comes_from_the_catalog_on_an_address_built_here(world):
    token = world.module.create_layer_tile_token(SCENE, "user-1")
    z, x, y = tile_at(world.module, SCENE)
    tiles = world.tiles()
    content = tiles.tile(token, "user-1", ON, z, x, y)
    call, source = world.server.calls[0], SCENE["source"]
    assert near(pixels(content)[0], RED)
    assert (call.method, call.allow_redirects) == ("GET", False)
    assert call.url == (
        f"https://planetarycomputer.microsoft.com/api/data/v1/collections/{source['collection']}/items/{source['item']}"
        f"/tiles/WebMercatorQuad/{z}/{x}/{y}@1x.webp"
    )
    assert ("assets", "B04") in call.params and "Authorization" not in call.headers
    # The second time it is already here, and the action isn't read again.
    assert tiles.tile(token, "user-1", ON, z, x, y) == content
    assert len(world.server.calls) == 1 and len(world.reads) == 1
    logged = json.dumps(world.logs, default=str)
    assert token not in logged and source["item"] not in logged and str(x) + "/" not in logged


def test_a_tile_that_cannot_show_the_layer_asks_nothing(world):
    token = world.module.create_layer_tile_token(SCENE, "user-1")
    z, x, y = tile_at(world.module, SCENE)
    tiles = world.tiles()
    assert tiles.tile(token, "user-1", ON, z, (x + 2 ** (z - 1)) % 2 ** z, y) == world.module.EMPTY_TILE
    assert tiles.tile(token, "user-1", ON, SCENE["min_zoom"] - 1, 0, 0) == world.module.EMPTY_TILE
    for bad in ((23, 0, 0), (-1, 0, 0), (3, 8, 0), (3, 0, -1)):
        refused(world, lambda: tiles.tile(token, "user-1", ON, *bad), 400, "invalid_tile")
    refused(world, lambda: tiles.tile(token, "user-1", {**ON, "enable_map_raster_layers": False}, z, x, y), 404, "layers_off")
    assert world.server.calls == [] and near(pixels(world.module.EMPTY_TILE)[0], CLEAR)


@pytest.mark.parametrize("status", [404, 424])
def test_no_picture_is_a_clear_tile_and_is_remembered(world, status):
    world.server.tiles[SCENE["source"]["item"]] = Reply(b'{"error": "outside bounds"}', status)
    token = world.module.create_layer_tile_token(SCENE, "user-1")
    tiles = world.tiles()
    for _ in range(2):
        assert tiles.tile(token, "user-1", ON, *tile_at(world.module, SCENE)) == world.module.EMPTY_TILE
    assert len(world.server.calls) == 1


@pytest.mark.parametrize("change", [
    {"is_enabled": False}, {"type": "sql_query"}, {"id": "another"},
    {"additionalFields": {"catalog_source": "geocatalog"}},
    {"additionalFields": {"catalog_source": "public_catalog", "allowed_collections": ["landsat-c2-l2"]}},
    {"additionalFields": {"catalog_source": "public_catalog", "allowed_presets": ["ndvi"]}},
])
def test_a_layer_stops_with_its_action_even_when_its_tiles_are_cached(world, change):
    token = world.module.create_layer_tile_token(SCENE, "user-1")
    place, tiles = tile_at(world.module, SCENE), world.tiles()
    tiles.tile(token, "user-1", ON, *place)
    world.action.update(change)
    world.module._ACTIONS.clear()
    refused(world, lambda: tiles.tile(token, "user-1", ON, *place), 404, "layer_unavailable")
    assert len(world.server.calls) == 1


def test_the_action_types_own_switch_stops_its_layers(world):
    token = world.module.create_layer_tile_token(SCENE, "user-1")
    off = {**ON, "enable_planetary_computer_action": False}
    refused(world, lambda: world.tiles().tile(token, "user-1", off, *tile_at(world.module, SCENE)), 404, "layer_unavailable")


def test_group_and_personal_actions_are_read_through_their_owner(world):
    for scope in ("group", "personal"):
        source = {**SCENE["source"], "action_scope": scope, "action_owner_id": "owner-1", "action_id": "act-9"}
        layer = {**SCENE, "source": source}
        world.actions[(scope, "owner-1", "act-9")] = {**world.action, "id": "act-9"}
        token = world.module.create_layer_tile_token(layer, "user-1")
        assert world.tiles().tile(token, "user-1", ON, *tile_at(world.module, layer)) != world.module.EMPTY_TILE
        # Only a global action may use SimpleChat's own identity to read a GeoCatalog.
        world.actions[(scope, "owner-1", "act-9")] = {
            **world.action, "id": "act-9", "endpoint": GEO_HOST, "additionalFields": {"catalog_source": "geocatalog"},
        }
        world.module._ACTIONS.clear()
        token = world.module.create_layer_tile_token({**layer, "source": {**source, "type": "geocatalog"}}, "user-1")
        refused(world, lambda: world.tiles().tile(token, "user-1", ON, *tile_at(world.module, layer)), 404, "layer_unavailable")


def geocatalog_layer(world, options):
    world.action.update({"endpoint": GEO_HOST, "additionalFields": {"catalog_source": "geocatalog"}})
    world.server.options = [{"id": "ndvi", "name": "NDVI", "type": "raster-tile", "options": options}]
    return {**SCENE, "source": {**SCENE["source"], "type": "geocatalog", "render": "ndvi"}}


def test_a_geocatalog_tile_uses_its_own_view_and_keeps_the_plus_sign(world):
    layer = geocatalog_layer(
        world, "nodata=0&expression=(B08-B04)/(B08+B04)&rescale=-1,1&colormap_name=rdylgn&asset_as_band=true&format=png",
    )
    token = world.module.create_layer_tile_token(layer, "user-1")
    z, x, y = tile_at(world.module, layer)
    world.tiles().tile(token, "user-1", ON, z, x, y)
    call = world.server.calls[-1]
    source = layer["source"]
    assert call.url == f"{GEO_HOST}/data/collections/{source['collection']}/items/{source['item']}/tiles/WebMercatorQuad/{z}/{x}/{y}@1x.webp"
    assert call.params == [
        ("nodata", "0"), ("expression", "(B08-B04)/(B08+B04)"), ("rescale", "-1,1"), ("colormap_name", "rdylgn"),
        ("asset_as_band", "true"), ("api-version", "2026-04-15"),
    ]
    assert call.headers["Authorization"] == "Bearer catalog-token"


@pytest.mark.parametrize("options", ["", "assets=B04&url=https://evil.example", "assets", "assets=B04&api-version=1", None])
def test_a_view_that_asks_for_anything_else_is_not_drawn(world, options):
    layer = geocatalog_layer(world, options)
    token = world.module.create_layer_tile_token(layer, "user-1")
    refused(world, lambda: world.tiles().tile(token, "user-1", ON, *tile_at(world.module, layer)), 404, "layer_unavailable")
    assert all(call.url.endswith("/render-options") for call in world.server.calls)


def test_scenes_are_combined_here_with_the_first_on_top(world):
    first, second, *rest = MOSAIC["source"]["items"]
    world.server.tiles.update({first: picture(RED, right=CLEAR), second: picture(BLUE)})
    token = world.module.create_layer_tile_token(MOSAIC, "user-1")
    tiles, place = world.tiles(), tile_at(world.module, MOSAIC)
    left, right = pixels(tiles.tile(token, "user-1", ON, *place))
    assert near(left, RED) and near(right, BLUE)
    # Nothing more is read once the tile is full, nothing is written, and the result is kept.
    assert [call.method for call in world.server.calls] == ["GET", "GET"]
    tiles.tile(token, "user-1", ON, *place)
    assert len(world.server.calls) == 2


@pytest.mark.parametrize("content", [b"<html>sign in</html>", picture(form="PNG"), picture(size=512), picture()[:24]])
def test_only_a_tile_sized_webp_is_passed_on(world, content):
    world.server.tiles[SCENE["source"]["item"]] = content
    token = world.module.create_layer_tile_token(SCENE, "user-1")
    refused(world, lambda: world.tiles().tile(token, "user-1", ON, *tile_at(world.module, SCENE)), 502, "tile_unreadable")


@pytest.mark.parametrize("status, answer", [
    (429, (503, "catalog_busy")), (500, (502, "catalog_failed")), (302, (502, "catalog_failed")), (403, (502, "catalog_failed")),
])
def test_a_catalog_failure_is_plain_and_not_remembered(world, status, answer):
    world.server.tiles[SCENE["source"]["item"]] = Reply(b"secret detail", status)
    token = world.module.create_layer_tile_token(SCENE, "user-1")
    tiles, place = world.tiles(), tile_at(world.module, SCENE)
    assert "secret" not in refused(world, lambda: tiles.tile(token, "user-1", ON, *place), *answer).message
    world.server.tiles.clear()
    assert near(pixels(tiles.tile(token, "user-1", ON, *place))[0], RED)


def test_the_limit_counts_fetches_per_person_and_opens_again(world):
    now = [0.0]
    settings = {**ON, "map_layer_tile_limit_per_user": 10, "map_layer_tile_limit_window_seconds": 60}
    tiles = world.tiles(limiter=world.module.TileLimiter(clock=lambda: now[0]))
    z, x, y = tile_at(world.module, SCENE, 14)
    mine, theirs = (world.module.create_layer_tile_token(SCENE, person) for person in ("user-1", "user-2"))
    for step in range(10):
        tiles.tile(mine, "user-1", settings, z, x + step, y)
    late = refused(world, lambda: tiles.tile(mine, "user-1", settings, z, x + 10, y), 429, "too_many_tiles")
    assert 0 < late.retry_after <= 61
    tiles.tile(mine, "user-1", settings, z, x, y)  # already here
    tiles.tile(theirs, "user-2", settings, z, x + 10, y)
    now[0] = 61
    tiles.tile(mine, "user-1", settings, z, x + 11, y)


def test_limits_are_kept_in_range(world):
    read = world.module.normalize_tile_limit
    assert [read("map_layer_tile_limit_per_user", value) for value in (None, "x", "5", "700", "999999999")] == [600, 600, 10, 700, 100000]
    assert read("map_layer_tile_limit_window_seconds", "1") == 60


def test_the_cache_is_bounded_in_number_size_and_age(world, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(world.module, "TILE_CACHE_ENTRIES", 3)
    monkeypatch.setattr(world.module, "TILE_CACHE_BYTES", 100)
    cache = world.module.TileCache(clock=lambda: now[0])
    for name in "abcd":
        cache.put(name, b"x" * 10)
    assert cache.get("a") is None and cache.get("b") == b"x" * 10
    cache.put("e", b"x" * 95)
    assert cache.get("b") is None and cache.get("e") is not None
    now[0] = world.module.TILE_CACHE_SECONDS
    assert cache.get("e") is None and cache._bytes == 0


def test_only_so_many_fetches_run_at_once(world):
    release, started = threading.Event(), threading.Event()
    real = world.server.request

    def slow(*args, **kwargs):
        started.set()
        release.wait(5)
        return real(*args, **kwargs)

    world.server.request = slow
    tiles = world.tiles(max_fetches=1, wait_seconds=0.05)
    token = world.module.create_layer_tile_token(SCENE, "user-1")
    z, x, y = tile_at(world.module, SCENE, 14)
    worker = threading.Thread(target=lambda: tiles.tile(token, "user-1", ON, z, x, y))
    worker.start()
    try:
        started.wait(5)
        refused(world, lambda: tiles.tile(token, "user-1", ON, z, x + 1, y), 503, "tiles_busy")
    finally:
        release.set()
        worker.join(5)


def test_the_route_is_signed_in_and_takes_only_a_token_and_numbers():
    text = (APP_DIR / "route_backend_map_layers.py").read_text(encoding="utf-8")
    routes = [node for node in ast.walk(ast.parse(text)) if isinstance(node, ast.FunctionDef) and node.name == "map_layer_tile_api"]
    assert [ast.unparse(item).split("(")[0] for item in routes[0].decorator_list] == [
        "bp.route", "swagger_route", "login_required", "user_required",
    ]
    # The tile route reads the token and three numbers, and the features route its token and the box on screen.
    assert text.count("request.args") == 4 and '_tile_number("z"), _tile_number("x"), _tile_number("y")' in text
    app = (APP_DIR / "app.py").read_text(encoding="utf-8")
    assert "register_route_blueprint('backend_map_layers', register_route_backend_map_layers, user_required_blueprint)" in app


def test_a_map_gives_tokens_only_after_checking_the_person_may_open_it():
    tree = ast.parse((APP_DIR / "route_backend_shared_maps.py").read_text(encoding="utf-8"))
    makers = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and not node.name.startswith("register_")
              and "add_tile_tokens(" in ast.unparse(node)]
    assert [node.name for node in makers] == ["shared_map_snapshot_api"]
    text = ast.unparse(makers[0])
    assert text.index("_requested_access(map_id)") < text.index("add_tile_tokens(snapshot.get('layers'), get_current_user_id()")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
