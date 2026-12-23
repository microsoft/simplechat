#!/usr/bin/env python3
# test_geotiff_preview.py
"""
Functional test for the GeoTIFF preview (#2269).
Version: 1.0.400
Implemented in: 1.0.400

This test ensures that a raster's preview is scaled from its own values, hides pixels with no data,
keeps class colours and takes the same memory whatever the size of the file; that it is stored beside
the original, shown in place of it and deleted with it; that image analysis reads the preview and
never the original; and that a chat upload shows the same preview.
"""

import ast
import copy
import io
import json
import logging
import mimetypes
import os
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path

import numpy as np
import pytest
import rasterio
from azure.cosmos import CosmosDict
from flask import Flask, jsonify
from PIL import Image
from rasterio.enums import ColorInterp
from rasterio.transform import from_origin

TEST_ROOT = Path(__file__).resolve().parent
REPO_ROOT = TEST_ROOT.parent
APP_ROOT = REPO_ROOT / "application" / "single_app"
sys.path[:0] = [str(TEST_ROOT), str(APP_ROOT)]

import functions_geotiff as geotiff  # noqa: E402
from content_screening import access  # noqa: E402
from functions_image_formats import ImageFormatError, to_browser_image  # noqa: E402
from public_errors import PublicValueError  # noqa: E402
from test_support import raster_files  # noqa: E402

MB = 1024 * 1024
PLACE = {"crs": raster_files.UTM_12N, "transform": from_origin(*raster_files.UTM_ORIGIN, 10, 10)}


def write(path, bands, colours=None, colormap=None, **profile):
    bands = np.asarray(bands)
    bands = bands[None] if bands.ndim == 2 else bands
    with rasterio.open(path, "w", driver="GTiff", count=len(bands), height=bands.shape[1], width=bands.shape[2],
                       dtype=bands.dtype, **{**PLACE, **profile}) as dataset:
        dataset.write(bands)
        if colours:
            dataset.colorinterp = colours
        if colormap:
            dataset.write_colormap(1, colormap)
    return path


def picture(preview):
    image = Image.open(io.BytesIO(preview.png))
    assert image.format == "PNG"
    return np.asarray(image.convert("RGBA"))


# --- Drawing -----------------------------------------------------------------------------------

def test_an_elevation_raster_shows_relief_and_hides_missing_data(tmp_path):
    heights = np.linspace(1500, 1900, 100 * 80, dtype="float32").reshape(80, 100)
    heights[:10, :10] = -9999
    heights[40, 40] = 90000  # One bad value must not flatten the rest.
    preview = geotiff.render_preview(write(tmp_path / "dem.tif", heights, nodata=-9999))
    pixels = picture(preview)
    assert pixels.shape == (80, 100, 4)
    assert (pixels[:10, :10, 3] == 0).all() and (pixels[10:, 10:, 3] == 255).all()
    shown = pixels[pixels[..., 3] == 255][:, 0]
    assert shown.min() == 0 and shown.max() == 255 and len(np.unique(shown)) > 200
    assert preview.bands == [1]
    assert 1500 < preview.low[0] < 1520 and 1880 < preview.high[0] < 1900


def test_nan_and_infinite_values_are_not_drawn(tmp_path):
    values = np.ones((20, 20), dtype="float32") * np.arange(20, dtype="float32")
    values[0, 0], values[0, 1] = np.nan, np.inf
    pixels = picture(geotiff.render_preview(write(tmp_path / "gaps.tif", values)))
    assert list(pixels[0, :3, 3]) == [0, 0, 255]


@pytest.mark.parametrize("colours, bands", [
    ((ColorInterp.undefined, ColorInterp.blue, ColorInterp.green, ColorInterp.red), [4, 3, 2]),
    ((ColorInterp.gray, ColorInterp.undefined, ColorInterp.undefined, ColorInterp.undefined), [1, 2, 3]),
])
def test_the_bands_named_red_green_and_blue_are_used(tmp_path, colours, bands):
    scene = np.random.default_rng(1).integers(0, 9000, (4, 30, 30)).astype("uint16")
    preview = geotiff.render_preview(write(tmp_path / "scene.tif", scene, colours=colours))
    assert preview.bands == bands and len(preview.low) == 3


def test_a_photograph_keeps_its_own_colours(tmp_path):
    photo = np.zeros((3, 10, 10), dtype="uint8")
    photo[0], photo[1], photo[2] = 100, 120, 140
    preview = geotiff.render_preview(write(tmp_path / "ortho.tif", photo, photometric="RGB"))
    assert (picture(preview)[..., :3] == (100, 120, 140)).all()
    assert preview.low is None and preview.high is None


def test_land_cover_keeps_its_class_colours(tmp_path):
    classes = np.tile(np.array([0, 1, 2, 9], dtype="uint8"), (4, 1))
    preview = geotiff.render_preview(write(
        tmp_path / "cover.tif", classes, nodata=0, colormap={1: (30, 120, 40, 255), 2: (40, 90, 200, 255)}))
    row = picture(preview)[0]
    assert tuple(row[1][:3]) == (30, 120, 40) and tuple(row[2][:3]) == (40, 90, 200)
    assert row[0][3] == 0


def test_a_flat_raster_and_an_empty_one(tmp_path):
    flat = geotiff.render_preview(write(tmp_path / "flat.tif", np.full((5, 5), 7, dtype="int16")))
    assert (picture(flat)[..., 0] == 128).all()
    empty = geotiff.render_preview(write(tmp_path / "empty.tif", np.full((5, 5), -1, dtype="int16"), nodata=-1))
    assert empty is None


def test_values_that_cannot_be_drawn_leave_no_preview(tmp_path, monkeypatch):
    radar = geotiff.render_preview(write(tmp_path / "radar.tif", np.ones((5, 5), dtype="complex64")))
    assert radar is None
    path = write(tmp_path / "strip.tif", np.ones((50, 50), dtype="float32"))
    monkeypatch.setattr(geotiff, "MAX_BLOCK_BYTES", 100)
    strip = geotiff.render_preview(path)
    assert strip is None


def test_a_large_raster_is_drawn_small(tmp_path):
    path = raster_files.write_geotiff(tmp_path / "wide.tif", width=5000, height=1000, dtype="int16")
    preview = geotiff.render_preview(path)
    assert Image.open(io.BytesIO(preview.png)).size == (1280, 256)


def test_preview_memory_does_not_follow_the_file(tmp_path):
    """A raster of 6.4 GB of values, drawn in a process of its own."""
    path = raster_files.write_geotiff(
        tmp_path / "huge.tif", width=40_000, height=40_000, sparse=True, tiled=True, blockxsize=512, blockysize=512, BIGTIFF="YES")
    script = (
        "import sys\n"
        f"sys.path.insert(0, {str(APP_ROOT)!r})\n"
        "import functions_geotiff as g\n"
        "try:\n"
        "    import resource\n"
        "    peak = lambda: resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024\n"
        "except ImportError:\n"
        "    import psutil\n"
        "    peak = lambda: psutil.Process().memory_info().peak_wset\n"
        "before = peak()\n"
        f"assert g.render_preview({str(path)!r}) is not None\n"
        "print(peak() - before)\n"
    )
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=180, check=False)
    assert result.returncode == 0, result.stderr
    assert int(result.stdout.split()[-1]) < 300 * MB


def test_the_index_record_gives_the_range_of_values(tmp_path):
    path = write(tmp_path / "dem.tif", np.linspace(1500, 1900, 400, dtype="float32").reshape(20, 20))
    preview = geotiff.render_preview(path)
    text = geotiff.build_geotiff_summary(geotiff.read_geotiff(path), "dem.tif", 10, preview)
    assert "Range of most values, from a sample of the pixels: band 1 1508 to 1892" in text
    json.dumps(geotiff.preview_document_metadata(preview), allow_nan=False)


# --- Storing, showing and deleting ---------------------------------------------------------------

def load(names, namespace, file_name="functions_documents.py"):
    """Compile only the named functions, so no Azure client is created."""
    tree = ast.parse((APP_ROOT / file_name).read_text(encoding="utf-8"))
    nodes = [copy.deepcopy(node) for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {node.name for node in nodes} == set(names)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), file_name, "exec"), namespace)  # noqa: S102


@pytest.fixture
def raster(tmp_path):
    return write(tmp_path / "upload.tmp", np.linspace(0, 100, 400, dtype="float32").reshape(20, 20))


@pytest.fixture
def ingest():
    """process_geotiff over in-memory storage and records."""
    state = types.SimpleNamespace(
        blobs={}, record={}, order=[], logged=[], analysed=[], chunks=[], screened=False, fail=False, analysis=None,
        settings={"enable_multimodal_vision": False},
    )

    class Container:
        def get_blob_client(self, path):
            def upload_blob(content, **_options):
                if state.fail:
                    raise OSError("storage is down")
                state.blobs[path] = content
            return types.SimpleNamespace(upload_blob=upload_blob)

    def analyse(path, *_args):
        state.analysed.append((mimetypes.guess_type(path)[0], Path(path).read_bytes()))
        if isinstance(state.analysis, Exception):
            raise state.analysis
        return state.analysis

    namespace = {
        "logging": logging, "os": os, "tempfile": tempfile, "PREVIEW_FILE_NAME": geotiff.PREVIEW_FILE_NAME,
        "log_event": lambda message, **extra: state.logged.append((message, extra)),
        "current_extraction": lambda _id: object() if state.screened else None,
        "_get_documents_container": lambda **_scope: types.SimpleNamespace(
            # A point read answers with the SDK's own response type.
            read_item=lambda item, partition_key: CosmosDict({"id": item, "blob_container": "documents"}, response_headers={}),
        ),
        "_get_blob_container_name": lambda **_scope: "documents", "_get_blob_service_client": lambda: None,
        "_ensure_blob_container_ready": lambda _client, _name: Container(),
        "get_settings": lambda: state.settings, "analyze_image_with_vision_model": analyse,
        "_is_usable_vision_analysis": lambda analysis: bool(analysis) and "error" not in analysis,
        "upload_to_blob": lambda **_kwargs: state.order.append("original"),
        "retain_pdf_image_source_without_enhanced_citations": lambda **_kwargs: state.order.append("original"),
        "save_chunks": lambda **kwargs: state.order.append("chunk") or state.chunks.append(kwargs) or {},
        **{name: getattr(geotiff, name) for name in (
            "render_preview", "geotiff_document_metadata", "preview_document_metadata", "build_geotiff_summary")},
    }
    load(["process_geotiff", "_add_raster_preview"], namespace)

    def update(**fields):
        state.record.update(fields)
        if "vision_analysis" in fields:
            state.order.append("vision")

    def run(path, enhanced=True, **scope):
        return namespace["process_geotiff"](
            document_id="doc-1", user_id="user-1", temp_file_path=str(path), original_filename="dem.tif",
            enable_enhanced_citations=enhanced, update_callback=update, details=geotiff.read_geotiff(path), **scope)

    state.run = run
    return state


@pytest.mark.parametrize("scope, folder", [
    ({}, "user-1"), ({"group_id": "group-1"}, "group-1"), ({"public_workspace_id": "public-1"}, "public-1"),
])
def test_the_preview_is_stored_beside_the_original(ingest, raster, scope, folder):
    ingest.run(raster, **scope)
    path = f"{folder}/geo-rasters/doc-1/preview.png"
    assert list(ingest.blobs) == [path] and ingest.blobs[path].startswith(b"\x89PNG")
    assert ingest.record["raster_preview_blob_path"] == path and ingest.record["raster_has_preview"] is True
    assert ingest.record["raster_render_bands"] == [1]
    assert ingest.analysed == [] and ingest.order == ["original", "chunk"]


def test_image_analysis_reads_the_preview_before_the_record_is_indexed(ingest, raster):
    ingest.settings["enable_multimodal_vision"] = True
    ingest.analysis = {"description": "A slope", "objects": ["ridge"], "text": ""}
    ingest.run(raster)
    (kind, content), = ingest.analysed
    assert kind == "image/png" and content.startswith(b"\x89PNG")
    assert ingest.record["vision_description"] == "A slope"
    assert ingest.order == ["original", "vision", "chunk"]


@pytest.mark.parametrize("trouble", ["storage", "analysis", "refused"])
def test_a_preview_that_fails_does_not_fail_the_upload(ingest, raster, trouble):
    ingest.settings["enable_multimodal_vision"] = True
    ingest.fail = trouble == "storage"
    ingest.analysis = RuntimeError("model is down") if trouble == "analysis" else {"error": "no"}
    assert ingest.run(raster)[0] == 1
    assert len(ingest.chunks) == 1 and "vision_analysis" not in ingest.record
    assert ("raster_has_preview" in ingest.record) is (trouble != "storage")


def test_no_preview_is_stored_without_storage_or_while_screening(ingest, raster):
    ingest.run(raster, enhanced=False)
    ingest.screened = True
    ingest.run(raster)
    assert ingest.blobs == {} and "raster_has_preview" not in ingest.record


def test_the_preview_and_map_copy_are_deleted_with_the_document():
    namespace = {"get_document_blob_storage_info": lambda *args, **kwargs: ("documents", "user-1/dem.tif")}
    load(["get_document_blob_delete_targets"], namespace)
    targets = namespace["get_document_blob_delete_targets"]({
        "raster_preview_blob_path": "user-1/geo-rasters/doc-1/preview.png", "raster_map_blob_path": "user-1/geo-rasters/doc-1/map.tif"})
    assert {("documents", "user-1/geo-rasters/doc-1/preview.png"), ("documents", "user-1/geo-rasters/doc-1/map.tif")} <= set(targets)
    source = (APP_ROOT / "functions_documents.py").read_text(encoding="utf-8")
    kept = source[source.index("persisted_paths = {"):source.index("if blob_path in persisted_paths")]
    assert 'document_item.get("raster_preview_blob_path"), document_item.get("raster_map_blob_path")' in kept
    assert {"raster_preview_blob_path", "raster_map_blob_path"} <= set(access.PRIVATE_DOCUMENT_FIELDS)


@pytest.fixture
def stored(monkeypatch):
    document = {
        "id": "doc-1", "file_name": "dem.tif", "geo_source_format": "GeoTIFF", "raster_file_size": 900 * MB,
        "raster_preview_blob_path": "user-1/geo-rasters/doc-1/preview.png",
    }
    monkeypatch.setattr(access, "get_available_blob_reference", lambda *args, **kwargs: (document, "documents", "user-1/dem.tif"))
    monkeypatch.setattr(access, "_screened", lambda _document: document.get("screened", False))
    monkeypatch.setattr(access, "document_provenance", lambda _document: {})
    monkeypatch.setattr(access, "assert_document_available", lambda *args, **kwargs: None)

    def read(purpose):
        return access.read_available_document_bytes(
            "doc-1", "user-1", purpose=purpose, blob_reader=lambda _container, path, _document: path.encode())

    return document, read


@pytest.mark.parametrize("purpose", ["preview", "image_preview", "citation", "model"])
def test_a_reader_that_shows_the_raster_gets_its_preview(stored, purpose):
    shown, content = stored[1](purpose)
    assert content == b"user-1/geo-rasters/doc-1/preview.png" and shown["file_name"] == "dem.png"
    assert stored[0]["file_name"] == "dem.tif"


def test_readers_of_the_file_itself_never_get_a_preview(stored):
    document, read = stored
    for purpose in ("download", "chat_file", "native"):
        with pytest.raises(ImageFormatError):
            read(purpose)  # Too large to load. A download is streamed instead (test_large_geospatial_uploads.py).
    size, document["raster_file_size"] = document["raster_file_size"], 1024
    for purpose in ("download", "chat_file", "native"):
        shown, content = read(purpose)
        assert content == b"user-1/dem.tif" and shown["file_name"] == "dem.tif"
    document["raster_file_size"] = size
    document["screened"] = True
    with pytest.raises(ImageFormatError):
        read("image_preview")  # A held document's preview has not been released.


def test_a_forced_download_asks_for_the_original():
    source = (APP_ROOT / "route_enhanced_citations.py").read_text(encoding="utf-8")
    assert 'purpose="download" if force_download else "citation"' in source


# --- Chat ----------------------------------------------------------------------------------------

def run_chat_reader(path, settings, name="dem.tif", **overrides):
    """The part of the upload route that reads a picture, run as the route runs it."""
    tree = ast.parse((APP_ROOT / "route_frontend_chats.py").read_text(encoding="utf-8"))
    upload = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "upload_file")
    body = next(
        node.body for node in ast.walk(upload) if isinstance(node, ast.Try) and any(
            isinstance(item, ast.Assign) and getattr(item.targets[0], "id", "") == "geotiff_details" for item in node.body)
    )
    start = next(index for index, item in enumerate(body) if isinstance(item, ast.Assign) and getattr(item.targets[0], "id", "") == "is_image_file")
    chain = next(index for index, item in enumerate(body) if index > start and isinstance(item, ast.If) and "DOCUMENT_EXTENSIONS" in ast.dump(item.test))
    names = ["temp_file_path", "filename", "file_ext", "file_ext_nodot", "settings", "user_id", "conversation_id"]
    statements = [copy.deepcopy(item) for item in body[start:chain + 1]]
    statements.append(ast.parse("return locals()").body[0])
    function = ast.FunctionDef(
        name="read_picture", args=ast.arguments(posonlyargs=[], args=[ast.arg(arg=item) for item in names], kwonlyargs=[], kw_defaults=[], defaults=[]),
        body=statements, decorator_list=[], type_params=[])
    analysed = []
    stub = types.ModuleType("functions_documents")
    stub.analyze_image_with_vision_model = lambda source, *_args: analysed.append(Path(source).read_bytes()) or {"description": "A slope"}
    import base64
    namespace = {
        "IMAGE_EXTENSIONS": {"tif", "tiff", "png"}, "DOCUMENT_EXTENSIONS": {"pdf"}, "os": os, "tempfile": tempfile, "time": time,
        "base64": base64, "mimetypes": mimetypes, "logging": logging, "jsonify": jsonify, "PublicValueError": PublicValueError,
        "public_error_message": lambda error, *_args, **_kwargs: str(error), "log_route_exception": lambda *_args: None,
        "log_event": lambda *_args, **_kwargs: None, "to_browser_image": to_browser_image,
        "is_geotiff_processing_enabled": lambda values: values.get("enable_geotiff_processing", True),
        "get_effective_document_intelligence_pdf_image_extraction_mode": lambda _settings: "read",
        "extract_content_with_extraction_engine": lambda *_args, **_kwargs: ("text from extraction", "", ""),
        **{item: getattr(geotiff, item) for item in ("PREVIEW_FILE_NAME", "read_geotiff", "render_preview", "build_geotiff_summary")},
        **overrides,
    }
    exec(compile(ast.fix_missing_locations(ast.Module(body=[function], type_ignores=[])), "upload_file", "exec"), namespace)  # noqa: S102
    sys_modules_entry = sys.modules.get("functions_documents")
    sys.modules["functions_documents"] = stub
    try:
        extension = os.path.splitext(name)[1]
        result = namespace["read_picture"](str(path), name, extension, extension.lstrip("."), settings, "user-1", "conversation-1")
    finally:
        if sys_modules_entry is None:
            del sys.modules["functions_documents"]
        else:
            sys.modules["functions_documents"] = sys_modules_entry
    return result, analysed


def test_a_chat_upload_shows_the_preview_and_says_where_it_is(raster):
    result, analysed = run_chat_reader(raster, {"enable_multimodal_vision": True})
    assert result["image_mime_type"] == "image/png" and result["image_display_filename"] == "dem.png"
    shown = np.asarray(Image.open(io.BytesIO(result["image_bytes"])).convert("L"))
    assert shown.std() > 50
    assert "GeoTIFF raster file: dem.tif" in result["extracted_content"]
    assert "Bounding box in WGS 84" in result["extracted_content"] and "text from extraction" not in result["extracted_content"]
    assert "Description: A slope" in result["extracted_content"]
    assert len(analysed) == 1 and analysed[0].startswith(b"\x89PNG")


def test_a_picture_tiff_in_a_chat_is_read_as_before(tmp_path, raster):
    scan = raster_files.write_picture(tmp_path / "scan.tif")
    result, analysed = run_chat_reader(scan, {"enable_multimodal_vision": True}, name="scan.tif")
    assert result["extracted_content"].startswith("text from extraction") and result["geotiff_preview"] is None
    assert analysed == [scan.read_bytes()]
    off, _ = run_chat_reader(raster, {"enable_geotiff_processing": False})
    assert off["extracted_content"] == "text from extraction"


def test_an_impossible_raster_in_a_chat_is_refused_with_the_reason(tmp_path):
    path = tmp_path / "huge.tif"
    path.write_bytes(raster_files.geotiff_header(4_000_000_000, 10))
    with Flask(__name__).app_context():
        (response, status), _ = run_chat_reader(path, {}, name="huge.tif")
        assert status == 400 and "huge.tif can't be used. It declares 4,000,000,000" in response.get_json()["error"]


# --- Classic pages -------------------------------------------------------------------------------

def test_the_three_classic_pages_share_one_map_details_script():
    for template, caller in (
        ("workspace.html", "static/js/workspace/workspace-documents.js"), ("group_workspaces.html", "templates/group_workspaces.html"),
        ("public_workspaces.html", "static/js/public/public_workspace.js"),
    ):
        assert "js/workspace/map-data-details.js" in (APP_ROOT / "templates" / template).read_text(encoding="utf-8")
        source = (APP_ROOT / caller).read_text(encoding="utf-8")
        assert "MapDataDetails?.detailsHtml(doc" in source and "MapDataDetails?.isRaster(doc) ? 'bi-layers'" in source
        assert "!doc?.geo_source_format && (is" in source  # No text extraction to change.


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
