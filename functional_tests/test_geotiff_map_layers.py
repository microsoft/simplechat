#!/usr/bin/env python3
# test_geotiff_map_layers.py
"""
Functional test for uploaded GeoTIFF files on maps (#2269).
Version: 1.0.468
Implemented in: 1.0.468

This test ensures that a raster's tiles land where the raster is, in several coordinate systems and at
every zoom; that tiles are cut by reading parts of a stored file; that a file which can't be cut as it is
gets one copy, with its state on the document; that a person who can't open the file gets no tile, layer
or value from it; and that values and statistics match the file and are bounded.
"""

import importlib
import io
import logging
import math
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import rasterio
from azure.core.exceptions import ResourceNotFoundError
from azure.cosmos.exceptions import CosmosResourceNotFoundError
from PIL import Image
from pyproj import Transformer
from rasterio.enums import ColorInterp
from rasterio.transform import from_origin
from shapely.geometry import box

TEST_ROOT = Path(__file__).resolve().parent
APP_ROOT = TEST_ROOT.parent / "application" / "single_app"
sys.path[:0] = [str(TEST_ROOT), str(APP_ROOT)]

import functions_raster_tiles as tiles  # noqa: E402
from content_screening.contracts import DocumentHeldError  # noqa: E402
from functions_blob_ranges import RANGE_BYTES, BlobRangeOpener  # noqa: E402
from functions_geotiff import GeoTiffError  # noqa: E402
from map_layer_contract import normalize_layer  # noqa: E402
from test_support import raster_files  # noqa: E402

MB = 1024 * 1024
OWNER, OTHER = "user-1", "user-2"


# --- Rasters and a store to read them from ---------------------------------------------------------


def write(path, bands, *, crs=raster_files.UTM_12N, transform=None, colours=None, colormap=None, overviews=(), **profile):
    bands = np.asarray(bands)
    bands = bands[None] if bands.ndim == 2 else bands
    transform = transform or from_origin(*raster_files.UTM_ORIGIN, 10, 10)
    with rasterio.open(
        path, "w", driver="GTiff", count=len(bands), height=bands.shape[1], width=bands.shape[2], dtype=bands.dtype,
        crs=crs, transform=transform, **profile,
    ) as dataset:
        dataset.write(bands)
        if colours:
            dataset.colorinterp = colours
        if colormap:
            dataset.write_colormap(1, colormap)
        if overviews:
            dataset.build_overviews(list(overviews))
    return path


class Storage:
    """Stands in for the storage account and counts what is read from it."""

    def __init__(self):
        self.blobs, self.reads, self.fail = {}, [], None

    def get_blob_client(self, container, blob):
        return _Blob(self, (container, blob))


class _Blob:
    def __init__(self, storage, key):
        self.storage, self.key = storage, key

    def _content(self):
        if self.storage.fail:
            raise self.storage.fail
        if self.key not in self.storage.blobs:
            raise ResourceNotFoundError("gone")
        return self.storage.blobs[self.key]

    def get_blob_properties(self):
        return SimpleNamespace(size=len(self._content()), etag="v1", last_modified=None)

    def download_blob(self, offset, length, **_conditions):
        content = self._content()[offset:offset + length]
        self.storage.reads.append((self.key[1], len(content)))
        return SimpleNamespace(readall=lambda: content)

    def upload_blob(self, handle, **_options):
        if self.storage.fail:
            raise self.storage.fail
        self.storage.blobs[self.key] = handle.read()

    def delete_blob(self):
        self._content()
        del self.storage.blobs[self.key]


def opened(path):
    storage = Storage()
    storage.blobs["c", "a.tif"] = Path(path).read_bytes()
    return storage, BlobRangeOpener(storage.get_blob_client("c", "a.tif"))


# --- Where tiles land ------------------------------------------------------------------------------


def tile_of(longitude, latitude, zoom):
    """The tile that holds a position and the pixel in it, from the published tile formula."""
    size = 2 ** zoom
    across = (longitude + 180) / 360 * size
    down = (1 - math.asinh(math.tan(math.radians(latitude))) / math.pi) / 2 * size
    return int(across), int(down), int(across % 1 * 256), int(down % 1 * 256)


PLACES = [
    ("EPSG:32612", from_origin(491000, 4509000, 10, 10)),
    ("EPSG:4326", from_origin(12.0, 48.0, 0.0002, 0.0001)),
    ("EPSG:32733", from_origin(300000, 6250000, 10, 10)),
    ("EPSG:3413", from_origin(-200000, -2200000, 25, 25)),
    ("EPSG:3857", from_origin(-9000000, 4500000, 20, 20)),
]


@pytest.mark.parametrize("crs, transform", PLACES, ids=[place[0] for place in PLACES])
def test_a_bright_square_lands_where_it_is_at_every_zoom(tmp_path, crs, transform):
    values = np.full((1200, 1200), 100, dtype="float32")
    values[700:900, 300:500] = 900
    path = write(tmp_path / "a.tif", values, crs=crs, transform=transform, tiled=True, blockxsize=256, blockysize=256, overviews=(2, 4, 8))
    to_wgs84 = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
    drawn = 0
    for zoom in (10, 11, 12, 13, 14):
        for column, row, bright in ((400, 800, True), (400, 500, False), (800, 800, False), (100, 100, False), (1100, 1100, False)):
            x, y, pixel_x, pixel_y = tile_of(*to_wgs84.transform(*(transform @ (column, row))), zoom)
            content = tiles.render_tile(path, None, zoom, x, y, "grey", [1], [(100, 900)])
            red, _green, _blue, alpha = Image.open(io.BytesIO(content)).convert("RGBA").getpixel((pixel_x, pixel_y))
            assert alpha > 200 and (red > 200 if bright else red < 60), (zoom, column, row, red)
            drawn += 1
    assert drawn == 25


@pytest.mark.parametrize("kind", ["plain", "nodata", "alpha", "mask"])
def test_a_tile_beside_the_raster_is_empty_and_its_edge_is_transparent(tmp_path, kind):
    values = np.full((200, 200), 5, dtype="uint8")
    if kind == "alpha":
        path = write(tmp_path / "a.tif", np.stack([values, values * 51]), colours=(ColorInterp.gray, ColorInterp.alpha))
    else:
        path = write(tmp_path / "a.tif", values, **({"nodata": 0} if kind == "nodata" else {}))
    if kind == "mask":
        with rasterio.Env(GDAL_TIFF_INTERNAL_MASK=True), rasterio.open(path, "r+") as dataset:
            dataset.write_mask(np.full((200, 200), 255, dtype="uint8"))
    longitude, latitude = Transformer.from_crs(raster_files.UTM_12N, "EPSG:4326", always_xy=True).transform(*raster_files.UTM_ORIGIN)
    x, y, _pixel_x, _pixel_y = tile_of(longitude, latitude, 13)
    assert tiles.render_tile(path, None, 13, x + 5, y, "grey", [1], [(0, 10)]) is None
    assert tiles.render_tile(path, None, 13, x, y + 40, "grey", [1], [(0, 10)]) is None
    alpha = np.asarray(Image.open(io.BytesIO(tiles.render_tile(path, None, 13, x, y, "grey", [1], [(0, 10)]))).convert("RGBA"))[..., 3]
    assert alpha.min() == 0 and alpha.max() == 255


def test_missing_values_are_transparent_and_classes_keep_their_colours(tmp_path):
    to_wgs84 = Transformer.from_crs(raster_files.UTM_12N, "EPSG:4326", always_xy=True)
    transform = from_origin(*raster_files.UTM_ORIGIN, 10, 10)
    classes = np.full((600, 600), 2, dtype="uint8")
    classes[:, 300:], classes[:300, :300] = 7, 0
    path = write(tmp_path / "cover.tif", classes, nodata=0, colormap={2: (200, 30, 40, 255), 7: (20, 90, 200, 255)})
    for (column, row), expected in {(150, 450): (200, 30, 40, 255), (450, 150): (20, 90, 200, 255), (150, 150): None}.items():
        x, y, pixel_x, pixel_y = tile_of(*to_wgs84.transform(*(transform @ (column, row))), 13)
        content = tiles.render_tile(path, None, 13, x, y, "natural", [1], [(0, 1)])
        found = Image.open(io.BytesIO(content)).convert("RGBA").getpixel((pixel_x, pixel_y))
        assert found[3] == 0 if expected is None else found == expected


# --- How much is read ------------------------------------------------------------------------------


def test_a_tile_reads_a_few_ranges_of_a_large_file_at_every_zoom(tmp_path):
    source = write(tmp_path / "source.tif", np.random.default_rng(2).normal(1000, 200, (6000, 6000)).astype("float32"))
    tiles.write_map_copy(source, tmp_path / "copy.tif")
    storage, opener = opened(tmp_path / "copy.tif")
    size = len(storage.blobs["c", "a.tif"])
    assert size > 60 * MB
    longitude, latitude = Transformer.from_crs(raster_files.UTM_12N, "EPSG:4326", always_xy=True).transform(521000, 4479000)
    for zoom in (8, 10, 12, 14):
        fresh = BlobRangeOpener(storage.get_blob_client("c", "a.tif"))
        x, y, _pixel_x, _pixel_y = tile_of(longitude, latitude, zoom)
        assert tiles.render_tile("copy.tif", fresh, zoom, x, y, "viridis", [1], [(500, 1500)])
        assert fresh.fetched_bytes < 16 * MB, (zoom, fresh.fetched_bytes)
    assert all(length <= RANGE_BYTES for _name, length in storage.reads)


def test_which_files_are_drawn_as_they_are(tmp_path, monkeypatch):
    values = np.zeros((1500, 1500), dtype="float32")
    small = write(tmp_path / "small.tif", values)
    assert tiles.map_layout(small).drawable and tiles.map_layout(small).raw_bytes == 1500 * 1500 * 4
    monkeypatch.setattr(tiles, "SMALL_RASTER_BYTES", 1 * MB)
    monkeypatch.setattr(tiles, "_MAX_COARSEST_SIDE", 512)
    assert not tiles.map_layout(small).drawable
    blocks = {"tiled": True, "blockxsize": 256, "blockysize": 256}
    tiled = write(tmp_path / "blocks.tif", values, **blocks)
    ready = write(tmp_path / "ready.tif", values, overviews=(2, 4), **blocks)
    assert not tiles.map_layout(tiled).drawable
    assert tiles.map_layout(ready).drawable
    tiles.write_map_copy(small, tmp_path / "copy.tif")
    assert tiles.map_layout(tmp_path / "copy.tif").drawable


def test_a_file_that_has_no_place_or_no_plain_values_is_refused(tmp_path):
    with pytest.raises(GeoTiffError, match="complex"):
        tiles.map_layout(write(tmp_path / "radar.tif", np.ones((9, 9), dtype="complex64")))
    with pytest.raises(GeoTiffError, match="coordinate system"):
        tiles.map_layout(write(tmp_path / "none.tif", np.ones((9, 9), dtype="uint8"), crs=None))


# --- Views -----------------------------------------------------------------------------------------


def bands_of(*colours):
    return {"raster_band_count": len(colours), "raster_bands": [
        {"band": index, "colour": colour} for index, colour in enumerate(colours, start=1)
    ]}


ELEVATION = {**bands_of("gray"), "raster_render_bands": [1]}
SCENE = {**bands_of("undefined", "blue", "green", "red"), "raster_render_bands": [4, 3, 2]}
COVER = {**bands_of("palette"), "raster_render_bands": [1]}


@pytest.mark.parametrize("details, render, bands, expected", [
    (ELEVATION, "", None, ("grey", [1])),
    (ELEVATION, "terrain", None, ("terrain", [1])),
    (SCENE, "", None, ("natural", [4, 3, 2])),
    (SCENE, "viridis", None, ("viridis", [4])),
    (SCENE, "", [2], ("grey", [2])),
    (SCENE, "natural", [1, 2, 3], ("natural", [1, 2, 3])),
    (COVER, "", None, ("natural", [1])),
    (COVER, "magma", None, ("magma", [1])),
])
def test_a_view_is_chosen_from_the_bands(details, render, bands, expected):
    assert tiles.check_view(details, render, bands) == expected


@pytest.mark.parametrize("details, render, bands", [
    (ELEVATION, "natural", None), (ELEVATION, "rainbow", None), (ELEVATION, "", [2]), (ELEVATION, "", [0]),
    (ELEVATION, "", ["1"]), (ELEVATION, "", [True]), (ELEVATION, "", "1"), (SCENE, "grey", [1, 2, 3]),
    (SCENE, "natural", [1]), (SCENE, "", [1, 2]),
])
def test_a_view_the_file_does_not_have_is_refused(details, render, bands):
    with pytest.raises(GeoTiffError):
        tiles.check_view(details, render, bands)


# --- The document behind a layer -------------------------------------------------------------------


def module(name, **attributes):
    stub = types.ModuleType(name)
    vars(stub).update(attributes)
    return stub


@pytest.fixture
def world(tmp_path, monkeypatch):
    storage, logs, updates = Storage(), [], []
    path = write(tmp_path / "dem.tif", np.linspace(1500, 1900, 300 * 300, dtype="float32").reshape(300, 300))
    storage.blobs["documents", "user-1/dem.tif"] = path.read_bytes()
    west, south, east, north = rasterio.warp.transform_bounds(raster_files.UTM_12N, "EPSG:4326", 491000, 4506000, 494000, 4509000)
    document = {
        "id": "doc-1", "user_id": OWNER, "file_name": "dem.tif", "geo_source_format": "GeoTIFF", "enhanced_citations": True,
        "geo_bbox": [west, south, east, north], "raster_width": 300, "raster_height": 300, **ELEVATION,
        "raster_bands": [{"band": 1, "colour": "gray", "description": "Elevation (m)"}],
        "raster_render_low": [1510.0], "raster_render_high": [1890.0], "raster_acquired_at": "2024-06-01T10:20:30",
    }
    state = SimpleNamespace(
        storage=storage, logs=logs, updates=updates, document=document, readers={OWNER: "personal"}, held=False, deleted=False,
        settings={"enable_map_raster_layers": True, "limit": 10 * 1024 * MB}, queued=[], path=path, asked=[],
    )

    def resolve(document_id, user_id, doc_scope="all", include_content=True):
        state.asked.append((document_id, user_id, doc_scope))
        scope = state.readers.get(user_id)
        if state.deleted or document_id != document["id"] or scope is None or doc_scope not in ("all", scope):
            return None
        return {"document": dict(document), "scope": scope}

    def update(document_id, user_id, **fields):
        if state.deleted:
            raise CosmosResourceNotFoundError(status_code=404, message="gone")
        assert document_id == "doc-1" and user_id == OWNER
        updates.append(fields)
        document.update({name: value for name, value in fields.items() if value is not None})

    def available(_container, _path, _user_id):
        if state.held:
            raise DocumentHeldError()

    stubs = {
        "config": module("config", CLIENTS={"storage_account_office_docs_client": storage}, SECRET_KEY="functional-test-secret"),
        "functions_appinsights": module("functions_appinsights", log_event=lambda message, **options: logs.append((message, options))),
        "content_screening.access": module("content_screening.access", assert_blob_available=available),
        "functions_document_locations": module(
            "functions_document_locations", get_document_blob_storage_info=lambda *_args, **_options: ("documents", "user-1/dem.tif")),
        "functions_documents": module(
            "functions_documents", get_document_metadata=lambda *_args: dict(document), update_document=update),
        "functions_search_service": module("functions_search_service", resolve_document_context=resolve),
        "functions_settings": module(
            "functions_settings", get_settings=lambda: state.settings, get_map_copy_limit_bytes=lambda settings: settings["limit"]),
    }
    for name, stub in stubs.items():
        monkeypatch.setitem(sys.modules, name, stub)
    for name in ("functions_raster_layers", "functions_map_layer_tokens"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    state.layers = importlib.import_module("functions_raster_layers")
    state.tokens = importlib.import_module("functions_map_layer_tokens")
    monkeypatch.setattr(state.layers, "_COPIES", SimpleNamespace(submit=lambda work, *args: state.queued.append((work, args))))
    yield state
    for name in ("functions_raster_layers", "functions_map_layer_tokens"):
        sys.modules.pop(name, None)


def needs_copy(world, monkeypatch):
    monkeypatch.setattr(sys.modules["functions_raster_tiles"], "SMALL_RASTER_BYTES", 1000)
    monkeypatch.setattr(sys.modules["functions_raster_tiles"], "_MAX_COARSEST_SIDE", 200)


def run_copy(world):
    work, args = world.queued.pop(0)
    work(*args)


def source_of(layer):
    return layer["source"]


def test_a_small_file_is_drawn_without_a_copy(world):
    assert world.layers.prepare_map_raster(world.document) == ("ready", "")
    assert world.queued == [] and world.updates == [{"raster_map_status": "ready"}]


def test_one_copy_is_made_and_then_used(world, monkeypatch):
    needs_copy(world, monkeypatch)
    assert world.layers.prepare_map_raster(world.document) == ("building", "")
    assert world.layers.prepare_map_raster(world.document) == ("building", "") and len(world.queued) == 1
    with pytest.raises(world.layers.RasterLayerError) as refused:
        world.layers.raster_layer(OWNER, {"document_id": "doc-1"}, world.settings)
    assert refused.value.error_type == "raster_preparing"
    run_copy(world)
    path = "user-1/geo-rasters/doc-1/map.tif"
    assert world.document["raster_map_status"] == "ready" and world.document["raster_map_blob_path"] == path
    assert world.document["raster_map_size"] == len(world.storage.blobs["documents", path])
    layer = world.layers.raster_layer(OWNER, {"document_id": "doc-1"}, world.settings)
    world.storage.reads.clear()
    raster = world.layers.open_layer_raster(source_of(layer), OWNER)
    longitude, latitude = (layer["bounds"][0] + layer["bounds"][2]) / 2, (layer["bounds"][1] + layer["bounds"][3]) / 2
    x, y, _pixel_x, _pixel_y = tile_of(longitude, latitude, 13)
    assert raster.tile(13, x, y, "grey", [1])
    assert world.storage.reads and {name for name, _length in world.storage.reads} == {path}


def test_a_copy_cut_off_by_a_restart_is_started_again(world, monkeypatch):
    needs_copy(world, monkeypatch)
    now = datetime.now(timezone.utc)
    world.document.update(raster_map_status="building", raster_map_started_at=(now - timedelta(hours=1)).isoformat())
    assert world.layers.prepare_map_raster(world.document)[0] == "building" and world.queued == []
    world.document["raster_map_started_at"] = (now - timedelta(hours=4)).isoformat()
    assert world.layers.prepare_map_raster(world.document)[0] == "building" and len(world.queued) == 1


def test_a_copy_that_fails_is_tried_again_when_asked(world, monkeypatch):
    needs_copy(world, monkeypatch)
    world.layers.prepare_map_raster(world.document)
    world.storage.fail = OSError("storage is down")
    run_copy(world)
    assert world.document["raster_map_status"] == "failed" and "raster_map_blob_path" not in world.document
    assert any(options.get("level") == logging.ERROR for _message, options in world.logs)
    world.storage.fail = None
    assert world.layers.prepare_map_raster(world.document)[0] == "building" and len(world.queued) == 1


def test_no_copy_is_started_without_the_disk_for_it(world, monkeypatch):
    needs_copy(world, monkeypatch)
    world.layers.prepare_map_raster(world.document)
    monkeypatch.setattr(world.layers.shutil, "disk_usage", lambda _path: SimpleNamespace(free=10))
    run_copy(world)
    assert world.document["raster_map_status"] == "failed" and len(world.storage.blobs) == 1


def test_a_document_deleted_while_its_copy_was_written_leaves_nothing(world, monkeypatch):
    needs_copy(world, monkeypatch)
    world.layers.prepare_map_raster(world.document)
    world.deleted = True
    run_copy(world)
    assert list(world.storage.blobs) == [("documents", "user-1/dem.tif")]


def test_a_file_that_cannot_be_drawn_says_why(world, monkeypatch):
    needs_copy(world, monkeypatch)
    world.settings["limit"] = 0
    status, reason = world.layers.prepare_map_raster(world.document)
    assert status == "unavailable" and "cloud-optimized" in reason and world.queued == []
    with pytest.raises(world.layers.RasterLayerError, match="dem.tif can't be drawn on a map"):
        world.layers.raster_layer(OWNER, {"document_id": "doc-1"}, world.settings)
    west, south, east, north = world.document["geo_bbox"]
    for bounds, words in (([170, south, -170, north], "180°"), (None, "position")):
        document = {**world.document, "geo_bbox": bounds, "raster_map_status": None}
        assert words in world.layers.prepare_map_raster(document)[1]


def test_storage_trouble_in_the_middle_of_a_tile_is_a_tile_error_and_passes(world, monkeypatch):
    layer = world.layers.raster_layer(OWNER, {"document_id": "doc-1"}, world.settings)
    raster = world.layers.open_layer_raster(source_of(layer), OWNER)
    x, y, _pixel_x, _pixel_y = tile_of((layer["bounds"][0] + layer["bounds"][2]) / 2, (layer["bounds"][1] + layer["bounds"][3]) / 2, 13)
    world.layers._OPEN.clear()
    working = _Blob.download_blob

    def broken(*_args, **_options):
        raise OSError("reset")

    monkeypatch.setattr(_Blob, "download_blob", broken)
    with pytest.raises(world.tokens.LayerTileError) as refused:
        raster.tile(13, x, y, "grey", [1])
    assert refused.value.status == 502
    monkeypatch.setattr(_Blob, "download_blob", working)
    assert raster.tile(13, x, y, "grey", [1])


def test_storage_trouble_is_not_recorded_against_the_file(world):
    world.storage.fail = OSError("storage is down")
    with pytest.raises(world.layers.RasterLayerError, match="just now"):
        world.layers.prepare_map_raster(world.document)
    assert world.updates == []


@pytest.mark.parametrize("change", ["off", "picture", "trouble"])
def test_an_upload_is_never_failed_by_its_map_copy(world, monkeypatch, change):
    needs_copy(world, monkeypatch)
    if change == "off":
        world.settings["enable_map_raster_layers"] = False
    elif change == "picture":
        world.document["geo_source_format"] = ""
    else:
        world.storage.fail = OSError("storage is down")
    world.layers.prepare_uploaded_raster("doc-1", OWNER)
    assert world.queued == [] and world.updates == []


def test_an_upload_starts_its_copy(world, monkeypatch):
    needs_copy(world, monkeypatch)
    world.layers.prepare_uploaded_raster("doc-1", OWNER)
    assert len(world.queued) == 1


# --- A layer ---------------------------------------------------------------------------------------


def test_a_layer_says_only_what_the_document_says(world):
    layer = world.layers.raster_layer(OWNER, {"document_id": "doc-1", "render": "terrain", "title": "Heights"}, world.settings)
    assert normalize_layer(layer) == layer
    assert layer["source"] == {
        "type": "uploaded_raster", "document_id": "doc-1", "document_scope": "personal", "render": "terrain", "bands": [1]}
    assert layer["title"] == "Heights" and layer["bounds"] == pytest.approx(world.document["geo_bbox"])
    assert layer["max_zoom"] == 14  # 10 m pixels at 40° north.
    assert (layer["legend"]["min"], layer["legend"]["max"]) == (1510, 1890)
    assert layer["acquired_at"].startswith("2024-06-01T10:20:30")


def test_a_layer_takes_nothing_but_the_view_from_a_model(world):
    for extra in ({"bounds": [0, 0, 1, 1]}, {"url": "https://example.com"}, {"document_scope": "public"}):
        with pytest.raises(world.layers.RasterLayerError):
            world.layers.raster_layer(OWNER, {"document_id": "doc-1", **extra}, world.settings)


def test_a_person_without_the_file_gets_nothing_from_it(world):
    layer = world.layers.raster_layer(OWNER, {"document_id": "doc-1"}, world.settings)
    with pytest.raises(world.tokens.LayerTileError) as refused:
        world.layers.open_layer_raster(source_of(layer), OTHER)
    assert refused.value.status == 404
    # The layer list asks the same question, so a layer that isn't served isn't listed either.
    assert world.layers.may_read_layer_file(source_of(layer), OWNER) is True
    assert world.layers.may_read_layer_file(source_of(layer), OTHER) is False
    for ask in (
        lambda: world.layers.raster_layer(OTHER, {"document_id": "doc-1"}, world.settings),
        lambda: world.layers.raster_values("doc-1", OTHER, [[-111.0, 40.7]]),
        lambda: world.layers.raster_statistics("doc-1", OTHER, None, 1),
    ):
        with pytest.raises(world.layers.RasterLayerError, match="No document with that id"):
            ask()


def test_access_is_asked_again_within_a_minute(world, monkeypatch):
    layer = world.layers.raster_layer(OWNER, {"document_id": "doc-1"}, world.settings)
    clock = [0.0]
    monkeypatch.setattr(world.layers, "_DOCUMENTS", world.layers._Recent(60, 10, clock=lambda: clock[0]))
    world.asked.clear()
    for _tile in range(20):
        world.layers.open_layer_raster(source_of(layer), OWNER)
    assert len(world.asked) == 1
    world.readers.clear()
    clock[0] = 61
    with pytest.raises(world.tokens.LayerTileError):
        world.layers.open_layer_raster(source_of(layer), OWNER)


def test_a_reader_still_sees_a_layer_that_cannot_be_drawn_just_now(world):
    layer = world.layers.raster_layer(OWNER, {"document_id": "doc-1"}, world.settings)
    world.document["raster_map_status"] = "failed"
    assert world.layers.may_read_layer_file(source_of(layer), OWNER) is True
    with pytest.raises(world.tokens.LayerTileError):
        world.layers.open_layer_raster(source_of(layer), OWNER)


def test_a_file_held_for_review_is_not_drawn_or_read(world):
    layer = world.layers.raster_layer(OWNER, {"document_id": "doc-1"}, world.settings)
    world.held = True
    assert world.layers.may_read_layer_file(source_of(layer), OWNER) is False
    with pytest.raises(world.tokens.LayerTileError):
        world.layers.open_layer_raster(source_of(layer), OWNER)
    for ask in (
        lambda: world.layers.raster_layer(OWNER, {"document_id": "doc-1"}, world.settings),
        lambda: world.layers.raster_values("doc-1", OWNER, [[-111.0, 40.7]]),
    ):
        with pytest.raises(world.layers.RasterLayerError, match="review"):
            ask()


def test_the_tile_route_serves_an_uploaded_raster(world, monkeypatch):
    planetary = module("functions_planetary_computer", CatalogClient=None, CatalogError=RuntimeError)
    monkeypatch.setitem(sys.modules, "functions_planetary_computer", planetary)
    monkeypatch.setitem(sys.modules, "functions_action_manifest", module("functions_action_manifest", get_action_origin=None))
    for name in ("functions_global_actions", "functions_group_actions", "functions_personal_actions"):
        reader = name.replace("functions_", "get_").removesuffix("s")
        monkeypatch.setitem(sys.modules, name, module(name, **{reader: lambda *_args, **_options: None}))
    monkeypatch.delitem(sys.modules, "functions_map_layers", raising=False)
    routes = importlib.import_module("functions_map_layers")
    service = routes.LayerTiles()
    layer = world.layers.raster_layer(OWNER, {"document_id": "doc-1"}, world.settings)
    x, y, _pixel_x, _pixel_y = tile_of((layer["bounds"][0] + layer["bounds"][2]) / 2, (layer["bounds"][1] + layer["bounds"][3]) / 2, 13)
    token = world.tokens.create_layer_tile_token(layer, OWNER)
    content = service.tile(token, OWNER, world.settings, 13, x, y)
    picture = Image.open(io.BytesIO(content))
    assert picture.size == (256, 256) and content != routes.EMPTY_TILE
    world.storage.reads.clear()
    assert service.tile(token, OWNER, world.settings, 13, x, y) == content and world.storage.reads == []
    assert service.tile(token, OWNER, world.settings, 13, x + 100, y) == routes.EMPTY_TILE
    others = world.tokens.create_layer_tile_token(layer, OTHER)
    with pytest.raises(world.tokens.LayerTileError):
        service.tile(others, OTHER, world.settings, 13, x, y)
    sys.modules.pop("functions_map_layers", None)


# --- Settings --------------------------------------------------------------------------------------


def test_the_admin_setting_is_kept_in_range():
    import admin_settings_fields
    source = (APP_ROOT / "functions_settings.py").read_text(encoding="utf-8")
    namespace = {}
    start, end = source.index("DEFAULT_GEOTIFF_MAP_COPY_MAX_MB = "), source.index("def get_max_file_size_mb(")
    exec(source[start:end], namespace)  # nosec B102 - the application's own source
    limit = namespace["get_map_copy_limit_bytes"]
    saved = (None, "", "junk", 0, "-5", "500", "999999")
    assert [limit({"geotiff_map_copy_max_mb": value}) // MB for value in saved] == [10240, 10240, 10240, 0, 0, 500, 102400]
    assert limit({}) == limit(None) == 10240 * MB
    field = next(item for item in admin_settings_fields.ADMIN_SETTINGS_FIELDS["map-imagery-card"] if item["key"] == "geotiff_map_copy_max_mb")
    assert field["default"] == namespace["DEFAULT_GEOTIFF_MAP_COPY_MAX_MB"]
    assert (field["min"], field["max"]) == namespace["GEOTIFF_MAP_COPY_RANGE_MB"]


# --- Values ----------------------------------------------------------------------------------------


def test_values_match_the_file(world):
    to_wgs84 = Transformer.from_crs(raster_files.UTM_12N, "EPSG:4326", always_xy=True)
    transform = from_origin(*raster_files.UTM_ORIGIN, 10, 10)
    with rasterio.open(world.path) as dataset:
        values = dataset.read(1)
    answer = world.layers.raster_values("doc-1", OWNER, [
        list(to_wgs84.transform(*(transform @ (column + 0.5, row + 0.5)))) for column, row in ((0, 0), (120, 40), (299, 299))
    ] + [[0.0, 0.0]])
    found = [place["values"][0]["value"] for place in answer["locations"][:3]]
    assert found == pytest.approx([values[0, 0], values[40, 120], values[299, 299]], rel=1e-6)
    assert answer["locations"][3] == {"position": [0.0, 0.0], "in_raster": False, "values": []}
    assert answer["band_names"] == {1: "Elevation (m)"} and answer["file_name"] == "dem.tif"


def test_statistics_match_the_file_and_stay_bounded(world, monkeypatch):
    with rasterio.open(world.path) as dataset:
        values = dataset.read(1).astype("float64")
    whole = world.layers.raster_statistics("doc-1", OWNER, None, 1)
    assert whole["pixels_used"] == values.size and whole["every_pixel_read"] is True and "note" not in whole
    assert (whole["minimum"], whole["maximum"], whole["mean"]) == pytest.approx((values.min(), values.max(), values.mean()), rel=1e-5)
    west, south, east, north = world.document["geo_bbox"]
    top = world.layers.raster_statistics("doc-1", OWNER, box(west, (south + north) / 2, east, north), 1)
    assert top["pixels_used"] == pytest.approx(values.size / 2, rel=0.02)
    assert top["mean"] == pytest.approx(values[:150].mean(), rel=0.001)
    with pytest.raises(world.layers.RasterLayerError, match="outside"):
        world.layers.raster_statistics("doc-1", OWNER, box(10, 10, 11, 11), 1)
    with pytest.raises(world.layers.RasterLayerError, match="band"):
        world.layers.raster_statistics("doc-1", OWNER, None, 2)
    monkeypatch.setattr(tiles, "MAX_STATISTICS_PIXELS", 10_000)
    sampled = world.layers.raster_statistics("doc-1", OWNER, None, 1)
    assert sampled["pixels_used"] <= 10_000 and "one pixel in 9" in sampled["note"]


def test_land_cover_is_counted_by_class(tmp_path):
    classes = np.full((100, 100), 2, dtype="uint8")
    classes[:25] = 7
    path = write(tmp_path / "cover.tif", classes, colours=[ColorInterp.palette], colormap={2: (1, 2, 3, 255), 7: (4, 5, 6, 255)})
    answer = tiles.area_statistics(path, None, None, 1)
    assert answer["classes"] == [{"value": 2, "share": 0.75}, {"value": 7, "share": 0.25}] and "mean" not in answer


def test_a_read_that_needs_too_much_of_the_file_stops(world, monkeypatch):
    monkeypatch.setattr(world.layers, "READ_TRANSFER_BYTES", 1000)
    with pytest.raises(world.layers.RasterLayerError) as refused:
        world.layers.raster_statistics("doc-1", OWNER, None, 1)
    assert refused.value.error_type == "too_much_to_read"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
