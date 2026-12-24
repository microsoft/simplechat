#!/usr/bin/env python3
# test_geotiff_support.py
"""
Functional test for GeoTIFF upload (#2269).
Version: 1.0.453
Implemented in: 1.0.393

This test ensures that a TIFF is told apart as map data by its bytes and never its name, that its
coordinate system, extent, resolution and bands are read without decoding pixels, that a header
claiming an impossible raster is refused before the native library opens it, that a TIFF without
georeferencing stays on the picture path, and that each kind of TIFF is held to its own size limit.
"""

import ast
import copy
import io
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import rasterio
from flask import Flask, jsonify, request
from pyproj import Transformer
from rasterio.control import GroundControlPoint
from rasterio.transform import Affine, from_origin

TEST_ROOT = Path(__file__).resolve().parent
APP_ROOT = TEST_ROOT.parent / "application" / "single_app"
sys.path[:0] = [str(TEST_ROOT), str(APP_ROOT)]

import functions_geotiff as geotiff  # noqa: E402
import functions_settings  # noqa: E402
import functions_upload_limits as limits  # noqa: E402
from public_errors import PublicValueError  # noqa: E402
from test_support import raster_files  # noqa: E402

MB = 1024 * 1024
DEFAULTS = {"max_file_size_mb": 5000, **functions_settings.UPLOAD_CATEGORY_LIMIT_DEFAULTS}


# --- Telling the two apart -------------------------------------------------------------------

def test_a_picture_is_not_map_data_and_never_opens_the_native_library(tmp_path, monkeypatch):
    path = raster_files.write_picture(tmp_path / "scan.tif")

    def refuse(*_args, **_kwargs):
        raise AssertionError("a picture reached rasterio")

    monkeypatch.setattr(geotiff.rasterio, "open", refuse)
    assert geotiff.read_geotiff(path) is None


def test_the_name_does_not_decide(tmp_path):
    disguised = raster_files.write_geotiff(tmp_path / "photo.png")
    assert geotiff.read_geotiff(disguised)["width"] == 60
    not_a_tiff = tmp_path / "map.tif"
    not_a_tiff.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(64))
    assert geotiff.read_geotiff(not_a_tiff) is None


@pytest.mark.parametrize("content", [
    b"", b"II", b"II*\x00", b"II*\x00\xff\xff\xff\xff", b"MM\x00+\x00\x08\x00\x00" + b"\xff" * 8,
    raster_files.geotiff_header(10, 10)[:40],
])
def test_a_damaged_header_is_not_map_data(tmp_path, content):
    path = tmp_path / "cut.tif"
    path.write_bytes(content)
    assert geotiff.read_geotiff(path) is None


@pytest.mark.parametrize("order", ["<", ">"])
@pytest.mark.parametrize("big", [False, True])
def test_the_scan_reads_both_byte_orders_and_bigtiff(order, big):
    stream = io.BytesIO(raster_files.geotiff_header(1234, 567, 3, order=order, big=big))
    stream.seek(9)
    header = geotiff.scan_tiff_header(stream)
    assert (header.width, header.height, header.bands) == (1234, 567, 3)
    assert header.is_bigtiff is big and header.has_geotiff_tags
    assert stream.tell() == 0


def test_tags_that_open_as_nothing_leave_a_picture(tmp_path):
    path = tmp_path / "claims.tif"
    path.write_bytes(raster_files.geotiff_header(20, 20))
    assert geotiff.read_geotiff(path) is None


@pytest.mark.parametrize("width,height,bands,message", [
    (4_000_000_000, 10, 1, "4,000,000,000 by 10 pixels"), (10, 0, 1, "10 by 0 pixels"), (10, 10, 50_000, "50,000 bands"),
])
def test_an_impossible_raster_is_refused_before_it_is_opened(tmp_path, monkeypatch, width, height, bands, message):
    path = tmp_path / "huge.tif"
    path.write_bytes(raster_files.geotiff_header(width, height, bands))
    monkeypatch.setattr(geotiff.rasterio, "open", lambda *a, **k: pytest.fail("the file was opened"))
    with pytest.raises(PublicValueError, match=message):
        geotiff.read_geotiff(path)


# --- What is read ----------------------------------------------------------------------------

def test_a_projected_elevation_raster(tmp_path):
    path = raster_files.write_geotiff(tmp_path / "dem.tif", nodata=-9999.0, tags={"TIFFTAG_DATETIME": "2026:08:24 10:00:00"})
    details = geotiff.read_geotiff(path)
    assert details["crs"] == "WGS 84 / UTM zone 12N (EPSG:32612)"
    assert (details["width"], details["height"], details["band_count"], details["dtype"]) == (60, 40, 1, "float32")
    assert details["nodata"] == -9999.0
    assert details["pixel_size"] == [10.0, 10.0] and details["pixel_unit"] == "metre"
    assert details["file_date"] == "2026-08-24T10:00:00" and details["acquired_at"] is None

    to_wgs84 = Transformer.from_crs(32612, 4326, always_xy=True)
    corners = [to_wgs84.transform(x, y) for x in (491000, 491600) for y in (4508600, 4509000)]
    west, south, east, north = details["bbox"]
    assert west == pytest.approx(min(x for x, _ in corners), abs=1e-6)
    assert east == pytest.approx(max(x for x, _ in corners), abs=1e-6)
    assert south == pytest.approx(min(y for _, y in corners), abs=1e-6)
    assert north == pytest.approx(max(y for _, y in corners), abs=1e-6)


def test_a_geographic_multi_band_scene(tmp_path):
    path = raster_files.write_geotiff(
        tmp_path / "scene.tif", bands=5, dtype="uint16", crs="EPSG:4326", photometric="RGB",
        transform=from_origin(-111.0, 41.0, 0.001, 0.001), descriptions=("red", "green", "blue", "nir"),
        imagery_tags={"ACQUISITIONDATETIME": "2026-08-23 18:59:11"},
    )
    details = geotiff.read_geotiff(path)
    assert details["crs"] == "WGS 84 (EPSG:4326)"
    assert details["bbox"] == [-111.0, 40.96, -110.94, 41.0]
    assert details["pixel_unit"] == "degree"
    assert [band["description"] for band in details["bands"]] == ["red", "green", "blue", "nir", None]
    assert [band["colour"] for band in details["bands"]][:3] == ["red", "green", "blue"]
    assert details["acquired_at"] == "2026-08-23T18:59:11"


def test_the_layout_of_the_file(tmp_path):
    plain = geotiff.read_geotiff(raster_files.write_geotiff(tmp_path / "strips.tif"))
    assert (plain["tiled"], plain["overviews"], plain["is_cog"], plain["is_bigtiff"]) == (False, [], False, False)
    tiled = geotiff.read_geotiff(raster_files.write_geotiff(
        tmp_path / "tiled.tif", width=512, height=512, tiled=True, blockxsize=256, blockysize=256,
        compress="deflate", overviews=(2, 4), BIGTIFF="YES",
    ))
    assert (tiled["tiled"], tiled["overviews"], tiled["is_bigtiff"], tiled["compression"]) == (True, [2, 4], True, "DEFLATE")
    from rasterio.shutil import copy as copy_raster
    copy_raster(tmp_path / "tiled.tif", tmp_path / "cog.tif", driver="COG")
    assert geotiff.read_geotiff(tmp_path / "cog.tif")["is_cog"] is True


def test_a_nan_nodata_value_can_be_stored(tmp_path):
    details = geotiff.read_geotiff(raster_files.write_geotiff(tmp_path / "nan.tif", nodata=float("nan")))
    assert details["nodata"] == "nan"
    json.dumps(geotiff.geotiff_document_metadata(details, 10), allow_nan=False)


def test_a_rotated_raster_keeps_its_pixel_size_and_whole_extent(tmp_path):
    transform = Affine.translation(*raster_files.UTM_ORIGIN) * Affine.rotation(30) * Affine.scale(10, -10)
    details = geotiff.read_geotiff(raster_files.write_geotiff(tmp_path / "turned.tif", transform=transform))
    assert details["pixel_size"] == pytest.approx([10.0, 10.0])
    left, bottom, right, top = details["native_bounds"]
    assert right - left == pytest.approx(719.6, abs=0.1) and top - bottom == pytest.approx(646.4, abs=0.1)


def test_a_raster_placed_by_control_points(tmp_path):
    path = tmp_path / "points.tif"
    points = [GroundControlPoint(row, col, -111 + col / 1000, 41 - row / 1000) for row in (0, 40) for col in (0, 60)]
    with rasterio.open(path, "w", driver="GTiff", width=60, height=40, count=1, dtype="uint8") as dataset:
        dataset.gcps = (points, "EPSG:4326")
    details = geotiff.read_geotiff(path)
    assert details["placed_by_points"] and details["pixel_size"] is None
    assert details["bbox"] == [-111.0, 40.96, -110.94, 41.0]
    assert "bounding box is approximate" in geotiff.build_geotiff_summary(details, "points.tif", 10)


def test_a_position_that_cannot_be_worked_out_is_said_and_not_guessed(tmp_path):
    details = geotiff.read_geotiff(raster_files.write_geotiff(
        tmp_path / "local.tif", crs='LOCAL_CS["Site grid",UNIT["metre",1]]',
    ))
    assert details["bbox"] is None
    assert "can't be worked out" in geotiff.build_geotiff_summary(details, "local.tif", 10)


def test_the_antimeridian_and_longitudes_past_180(tmp_path):
    across = geotiff.read_geotiff(raster_files.write_geotiff(
        tmp_path / "fiji.tif", crs="EPSG:4326", transform=from_origin(179.97, -17.0, 0.001, 0.001)))
    assert across["bbox"] == pytest.approx([179.97, -17.04, -179.97, -17.0])
    assert "crosses the 180th meridian" in geotiff.build_geotiff_summary(across, "fiji.tif", 10)
    whole = geotiff.read_geotiff(raster_files.write_geotiff(
        tmp_path / "globe.tif", width=360, height=180, crs="EPSG:4326", transform=from_origin(0, 90, 1, 1)))
    assert whole["bbox"] == [-180.0, -90.0, 180.0, 90.0]


def test_files_beside_the_tiff_are_not_read(tmp_path):
    path = raster_files.write_geotiff(tmp_path / "dem.tif")
    (tmp_path / "dem.tif.aux.xml").write_text(
        '<PAMDataset><PAMRasterBand band="1"><Description>planted</Description></PAMRasterBand></PAMDataset>', encoding="utf-8")
    assert geotiff.read_geotiff(path)["bands"][0]["description"] is None


def test_reading_a_huge_raster_stays_small(tmp_path):
    """The memory taken by the header of a 160 GB raster, in a process of its own."""
    path = raster_files.write_geotiff(
        tmp_path / "huge.tif", width=200_000, height=200_000, sparse=True, tiled=True, blockxsize=512, blockysize=512, BIGTIFF="YES")
    script = (
        "import sys, tracemalloc\n"
        f"sys.path.insert(0, {str(APP_ROOT)!r})\n"
        "import functions_geotiff as g\n"
        "try:\n"
        "    import resource\n"
        "    peak = lambda: resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024\n"
        "except ImportError:\n"
        "    import psutil\n"
        "    peak = lambda: psutil.Process().memory_info().peak_wset\n"
        "before = peak()\n"
        f"details = g.read_geotiff({str(path)!r})\n"
        "print(details['width'], peak() - before)\n"
    )
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, check=False)
    assert result.returncode == 0, result.stderr
    width, grown = map(int, result.stdout.split()[-2:])
    assert width == 200_000
    assert grown < 40 * MB


# --- The index record and the document ---------------------------------------------------------

def test_the_summary_states_what_and_where(tmp_path):
    path = raster_files.write_geotiff(tmp_path / "dem.tif", nodata=-9999.0, descriptions=("elevation",))
    details = geotiff.read_geotiff(path)
    text = geotiff.build_geotiff_summary(details, "north-block.tif", 5 * 1024 ** 3)
    for expected in (
        "north-block.tif", "60 by 40 pixels, 5.0 GB", "WGS 84 / UTM zone 12N (EPSG:32612)",
        "Bounding box in WGS 84 [west, south, east, north]", "Pixel size (resolution): 10 by 10 metre",
        "Bands: 1, data type float32", "Band 1, elevation", "No-data value: -9999.0",
    ):
        assert expected in text


def load_functions(names, namespace):
    """Compile only the named functions of functions_documents.py, so no Azure client is created."""
    tree = ast.parse((APP_ROOT / "functions_documents.py").read_text(encoding="utf-8"))
    nodes = [copy.deepcopy(node) for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {node.name for node in nodes} == set(names)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "functions_documents.py", "exec"), namespace)  # noqa: S102


@pytest.mark.parametrize("scope", [{}, {"group_id": "group-1"}, {"public_workspace_id": "public-1"}])
@pytest.mark.parametrize("enhanced", [True, False])
def test_process_geotiff_indexes_one_record_and_keeps_the_source(tmp_path, scope, enhanced):
    path = raster_files.write_geotiff(tmp_path / "upload.tmp")
    calls = {"blob": [], "retain": [], "chunks": [], "updates": []}
    import logging
    import os
    namespace = {
        "logging": logging, "os": os, "log_event": lambda *args, **kwargs: calls.setdefault("log", []).append(kwargs),
        "upload_to_blob": lambda **kwargs: calls["blob"].append(kwargs),
        "retain_pdf_image_source_without_enhanced_citations": lambda **kwargs: calls["retain"].append(kwargs),
        "render_preview": lambda _path: None,  # test_geotiff_preview.py covers the preview.
        "geotiff_document_metadata": geotiff.geotiff_document_metadata,
        "build_geotiff_summary": geotiff.build_geotiff_summary,
        "save_chunks": lambda **kwargs: calls["chunks"].append(kwargs) or {"total_tokens": 5, "model_deployment_name": "embed"},
    }
    load_functions(["process_geotiff"], namespace)
    details = geotiff.read_geotiff(path)
    result = namespace["process_geotiff"](
        document_id="document-1", user_id="user-1", temp_file_path=str(path), original_filename="dem.tif",
        enable_enhanced_citations=enhanced, update_callback=lambda **kwargs: calls["updates"].append(kwargs),
        details=details, **scope,
    )
    assert result == (1, 5, "embed")
    kept, unused = (calls["blob"], calls["retain"]) if enhanced else (calls["retain"], calls["blob"])
    assert len(kept) == 1 and not unused
    assert scope.items() <= kept[0].items() and scope.items() <= calls["chunks"][0].items()
    assert len(calls["chunks"]) == 1 and "GeoTIFF raster file: dem.tif" in calls["chunks"][0]["page_text_content"]
    fields = next(update for update in calls["updates"] if "geo_bbox" in update)
    assert fields["geo_source_format"] == "GeoTIFF" and fields["raster_width"] == 60
    assert fields["raster_file_size"] == path.stat().st_size
    # Where private data lies is not written to the logs.
    logged = json.dumps(calls["log"], default=str)
    assert not any(str(value) in logged for value in details["bbox"])


def test_the_upload_job_sends_only_map_data_to_the_raster_path():
    source = (APP_ROOT / "functions_documents.py").read_text(encoding="utf-8")
    job = source[source.index("def _process_document_upload_background_impl("):]
    assert job.index("elif geotiff_details is not None:") < job.index("elif file_ext in di_supported_extensions")
    detection = job[job.index("geotiff_details = None"):job.index("# --- 1. Dispatch")]
    assert "in ('.tif', '.tiff') and is_geotiff_processing_enabled(settings)" in detection
    assert "georeferenced=geotiff_details is not None" in detection


def test_text_extraction_cannot_be_changed_on_map_data():
    namespace = {"is_pdf_or_image_file_name": lambda name: True, "is_artifact_document": lambda document: False}
    load_functions(["validate_document_reprocess_source"], namespace)
    allowed, message = namespace["validate_document_reprocess_source"]({"file_name": "dem.tif", "geo_source_format": "GeoTIFF"})
    assert not allowed and "no text extraction" in message


@pytest.mark.parametrize("purpose", ["preview", "image_preview", "citation", "model", "native", "download", "chat_file"])
def test_a_large_raster_is_never_loaded_whole_to_be_shown(monkeypatch, purpose):
    from content_screening import access
    from functions_image_formats import ImageFormatError
    document = {"id": "document-1", "file_name": "dem.tif", "geo_source_format": "GeoTIFF", "raster_file_size": 65 * MB}
    loaded = []

    def read(size):
        document["raster_file_size"] = size
        return access.read_available_document_bytes(
            "document-1", "user-1", purpose=purpose, blob_reader=lambda *args: loaded.append(args) or b"bytes")

    monkeypatch.setattr(access, "get_available_blob_reference", lambda *args, **kwargs: (document, "container", "path"))
    monkeypatch.setattr(access, "_screened", lambda document: False)
    monkeypatch.setattr(access, "document_provenance", lambda document: {})
    monkeypatch.setattr(access, "assert_document_available", lambda *args, **kwargs: None)
    if purpose in ("download", "chat_file"):
        assert read(65 * MB)[1] == b"bytes"
    else:
        with pytest.raises(ImageFormatError) as refused:
            read(65 * MB)
        assert refused.value.status_code == 413 and not loaded
        assert read(64 * MB)[1] == b"bytes"  # A small one is previewed as a picture, as before.


# --- Limits ------------------------------------------------------------------------------------

@pytest.mark.parametrize("georeferenced,expected", [(None, 5000), (True, 5000), (False, 64)])
def test_a_tiff_has_the_limit_of_what_it_is(georeferenced, expected):
    for name in ("map.tif", "MAP.TIFF"):
        assert limits.effective_upload_limit(name, DEFAULTS, georeferenced).max_bytes == expected * MB
    assert limits.effective_upload_limit("photo.png", DEFAULTS, georeferenced).max_bytes == 64 * MB


def test_with_the_switch_off_every_tiff_is_a_picture():
    off = {**DEFAULTS, "enable_geotiff_processing": False}
    for georeferenced in (None, True, False):
        assert limits.effective_upload_limit("map.tif", off, georeferenced).max_bytes == 64 * MB
    assert not any("tif" in item["extensions"] for item in limits.build_upload_size_limits(off)["categories"] if item["id"] == "raster")


def test_a_raster_limit_below_the_picture_limit_applies_once_the_file_is_known():
    low = {**DEFAULTS, "upload_limit_raster_mb": 10}
    assert limits.effective_upload_limit("map.tif", low).max_bytes == 64 * MB
    assert limits.effective_upload_limit("map.tif", low, georeferenced=True).max_bytes == 10 * MB


@pytest.fixture
def upload_app():
    app = Flask(__name__)
    app.request_class = limits.UploadLimitedRequest
    app.extensions[limits.UPLOAD_SETTINGS_EXTENSION] = lambda: {
        **DEFAULTS, "upload_limit_picture_mb": 1, "upload_limit_raster_mb": 3,
    }
    app.register_error_handler(413, lambda error: (limits.build_too_large_payload(error, 5000 * MB), 413))
    for index, rule in enumerate(limits.UPLOAD_ROUTE_RULES):
        app.add_url_rule(rule, f"receive_{index}", lambda **_: jsonify(
            [len(file.read()) for file in request.files.getlist("file")]), methods=["POST"])
    return app


def padded(content, size):
    return io.BytesIO(content + bytes(size - len(content)))


@pytest.mark.parametrize("rule", [rule for rule in limits.UPLOAD_ROUTE_RULES if rule != "/upload"])
def test_every_workspace_route_looks_at_the_bytes(upload_app, rule):
    client, path = upload_app.test_client(), re.sub(r"<\w+>", "scope-1", rule)
    raster = raster_files.geotiff_header(10, 10)
    accepted = client.post(path, data={"file": [(padded(raster, 2 * MB), "map.tif"), (io.BytesIO(b"{}"), "a.json")]})
    assert accepted.status_code == 200 and accepted.get_json() == [2 * MB, 2]
    picture = raster_files.tiff_header([(256, 4, 1, 10), (257, 4, 1, 10)])
    refused = client.post(path, data={"file": (padded(picture, 2 * MB), "scan.tif")})
    assert refused.status_code == 413
    assert refused.get_json()["error"] == '"scan.tif" is 2 MB. Pictures over 1 MB can\'t be previewed or read by image analysis.'
    too_large = client.post(path, data={"file": (padded(raster, 4 * MB), "map.tif")})
    assert too_large.status_code == 413
    small_picture = client.post(path, data={"file": (padded(picture, MB), "scan.tif")})
    assert small_picture.status_code == 200


def test_a_chat_reads_every_tiff_as_a_picture(upload_app):
    raster = raster_files.geotiff_header(10, 10)
    response = upload_app.test_client().post("/upload", data={"file": (padded(raster, 2 * MB), "map.tif")})
    assert response.status_code == 413 and "Pictures over 1 MB" in response.get_json()["error"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
