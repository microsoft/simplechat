#!/usr/bin/env python3
# test_upload_size_limits.py
"""
Functional test for the upload size limits.
Version: 1.0.393
Implemented in: 1.0.343

This test ensures that the default upload limit is 5000 MB with one fallback for every reader,
that a file is held to the lower of the general limit and its type's ceiling, that an oversized
request or file is refused while the body is being read and never afterwards, and that the limits
sent to the browser hold nothing but numbers, extensions and wording.
"""

import ast
import json
import logging
import re
import subprocess
import sys
from io import BytesIO
from pathlib import Path

import pytest
from flask import Flask, jsonify, request
from werkzeug.test import EnvironBuilder, run_wsgi_app

ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP_ROOT))

import admin_settings_fields
import config
import functions_settings
import functions_upload_limits as limits
from functions_image_formats import MAX_INPUT_IMAGE_BYTES

MB = 1024 * 1024
DEFAULTS = {"max_file_size_mb": 5000, **functions_settings.UPLOAD_CATEGORY_LIMIT_DEFAULTS}


def limit_mb(name, settings):
    return limits.effective_upload_limit(name, settings).max_bytes // MB


@pytest.mark.parametrize("settings", [
    None, {}, {"max_file_size_mb": None}, {"max_file_size_mb": ""}, {"max_file_size_mb": 0},
    {"max_file_size_mb": -5}, {"max_file_size_mb": "abc"}, {"max_file_size_mb": 99999},
])
def test_missing_or_malformed_general_limit_is_the_default(settings):
    assert functions_settings.get_max_file_size_bytes(settings) == 5000 * MB


def test_a_saved_general_limit_is_kept():
    assert functions_settings.get_max_file_size_bytes({"max_file_size_mb": 150}) == 150 * MB
    assert functions_settings.get_max_file_size_bytes({"max_file_size_mb": "25"}) == 25 * MB
    merged = functions_settings.deep_merge_dicts(dict(DEFAULTS), {"max_file_size_mb": 150})
    settings = merged if isinstance(merged, dict) else {**DEFAULTS, "max_file_size_mb": 150}
    assert functions_settings.get_max_file_size_mb(settings) == 150


def test_no_reader_keeps_its_own_fallback():
    pattern = re.compile(r"""max_file_size_mb['"]?\s*(?:,\s*16|\)\s*\*|\|\|)|max_file_size_mb \| default""")
    sources = [
        path for folder, glob in ((APP_ROOT, "*.py"), (APP_ROOT / "templates", "**/*.html"))
        for path in folder.glob(glob)
    ] + list((APP_ROOT / "static" / "js").glob("**/*.js"))
    offenders = [path.name for path in sources if pattern.search(path.read_text(encoding="utf-8"))]
    assert not offenders, offenders


def test_the_ceiling_holds_the_largest_allowed_file():
    assert config.MAX_CONTENT_LENGTH > 5 * 1024 ** 3
    largest = functions_settings.MAX_FILE_SIZE_MB_CEILING * MB
    assert largest + limits.REQUEST_FRAMING_ALLOWANCE_BYTES <= config.MAX_CONTENT_LENGTH


def test_admin_fields_match_the_enforced_limits():
    fields = {field["key"]: field for field in admin_settings_fields.ADMIN_SETTINGS_FIELDS["file-size-limit-section"]}
    assert fields["max_file_size_mb"]["default"] == fields["max_file_size_mb"]["max"] == 5000
    pane = (APP_ROOT / "templates/admin/_panes/extraction.html").read_text(encoding="utf-8")
    assert 'id="max_file_size_mb" name="max_file_size_mb" min="1" max="5000"' in pane
    adjustable = [category for category in limits.ALL_UPLOAD_SIZE_CATEGORIES if category.setting]
    assert {category.setting for category in adjustable} == set(functions_settings.UPLOAD_CATEGORY_LIMIT_DEFAULTS)
    assert set(fields) == {
        "max_file_size_mb", "enable_geotiff_processing", "enable_large_geospatial_uploads", *functions_settings.LARGE_UPLOAD_LIMITS,
    } | {category.setting for category in adjustable}
    assert fields["enable_geotiff_processing"]["default"] is True and 'name="enable_geotiff_processing"' in pane
    for category in adjustable:
        assert fields[category.setting]["default"] == category.default_mb
        assert fields[category.setting]["max"] == category.max_mb
        assert f'name="{category.setting}" min="1" max="{category.max_mb}"' in pane


@pytest.mark.parametrize("name,expected", [
    ("report.docx", 500), ("deck.PPTX", 500), ("scan.pdf", 500), ("photo.png", 64), ("map.tif", 5000),
    ("rows.csv", 250), ("book.xlsx", 250), ("call.mp3", 300), ("clip.mp4", 2000), ("notes.one", 128),
    ("places.geojson", 100), ("places.kml", 100), ("places.kmz", 100), ("places.gpx", 100),
    ("places.gpkg", 100), ("places.zip", 100), ("data.json", 5000), ("noextension", 5000),
])
def test_each_file_type_has_its_ceiling(name, expected):
    assert limit_mb(name, DEFAULTS) == expected


def test_the_picture_default_is_the_image_reader_bound():
    assert functions_settings.UPLOAD_CATEGORY_LIMIT_DEFAULTS["upload_limit_picture_mb"] * MB == MAX_INPUT_IMAGE_BYTES


def test_the_lower_limit_applies():
    assert limit_mb("report.docx", {**DEFAULTS, "max_file_size_mb": 150}) == 150
    assert limits.effective_upload_limit("report.docx", {**DEFAULTS, "max_file_size_mb": 150}).category is None
    assert limit_mb("report.docx", {**DEFAULTS, "upload_limit_extraction_mb": 4}) == 4
    # A stored value above what the service accepts is held to it.
    assert limit_mb("report.docx", {**DEFAULTS, "upload_limit_extraction_mb": 900}) == 500


def test_a_pdf_that_can_be_split_gets_the_general_limit():
    assert limit_mb("scan.pdf", {**DEFAULTS, "enable_enhanced_citations": True}) == 5000
    assert limit_mb("report.docx", {**DEFAULTS, "enable_enhanced_citations": True}) == 500


def test_refusal_names_the_file_size_limit_and_reason():
    assert limits.upload_size_refusal("report.docx", 620 * MB, DEFAULTS) == (
        '"report.docx" is 620 MB. Office and PDF files over 500 MB can\'t be read by text extraction.'
    )
    assert limits.upload_size_refusal("data.json", 6000 * MB, DEFAULTS) == (
        '"data.json" is 6000 MB. The upload limit is 5000 MB.'
    )
    assert limits.upload_size_refusal("report.docx", 500 * MB, DEFAULTS) is None
    assert "is 500.1 MB" in limits.upload_size_refusal("report.docx", 500 * MB + 1, DEFAULTS)


def test_a_submitted_form_is_clamped_and_absent_fields_are_kept():
    current = {**DEFAULTS, "max_file_size_mb": 150, "upload_limit_audio_mb": 200}
    stored = limits.normalize_upload_limit_settings(
        {"max_file_size_mb": "99999", "upload_limit_video_mb": "junk", "upload_limit_picture_mb": "100"}, current,
    )
    assert stored == {
        "max_file_size_mb": 5000, "upload_limit_extraction_mb": 500, "upload_limit_picture_mb": 100,
        "upload_limit_tabular_mb": 250, "upload_limit_geospatial_mb": 100, "upload_limit_raster_mb": 5000,
        "upload_limit_audio_mb": 200, "upload_limit_video_mb": 2000,
    }
    assert limits.normalize_upload_limit_settings({}, current)["max_file_size_mb"] == 150


def test_browser_table_holds_only_limits():
    secret = "never-send-this"
    table = limits.build_upload_size_limits({
        **DEFAULTS, "azure_openai_gpt_key": secret, "office_docs_storage_account_url": secret,
    })
    assert secret not in json.dumps(table)
    assert set(table) == {"max_file_size_mb", "categories"}
    for category in table["categories"]:
        assert set(category) == {"id", "label", "extensions", "limit_mb", "reason", "workspace_only"}
        assert category["workspace_only"] is (category["id"] == "raster")
    extraction = next(item for item in table["categories"] if item["id"] == "extraction")
    assert "pdf" in extraction["extensions"]
    split = limits.build_upload_size_limits({**DEFAULTS, "enable_enhanced_citations": True})
    assert "pdf" not in next(item for item in split["categories"] if item["id"] == "extraction")["extensions"]


def load_app_function(name, namespace):
    """Run one real function out of app.py, which cannot be imported whole in a test."""
    tree = ast.parse((APP_ROOT / "app.py").read_text(encoding="utf-8"))
    node = next(item for item in tree.body if isinstance(item, ast.FunctionDef) and item.name == name)
    node.decorator_list = []
    exec(compile(ast.Module([node], []), "app.py", "exec"), namespace)  # noqa: S102
    return namespace[name]


@pytest.fixture
def upload_app():
    app = Flask(__name__)
    app.request_class = limits.UploadLimitedRequest
    app.config["MAX_CONTENT_LENGTH"] = 40 * MB
    app.stored = {"max_file_size_mb": 5000, **functions_settings.UPLOAD_CATEGORY_LIMIT_DEFAULTS}
    app.extensions[limits.UPLOAD_SETTINGS_EXTENSION] = lambda: app.stored
    app.events = []
    handler = load_app_function("handle_request_too_large", {
        "build_too_large_payload": limits.build_too_large_payload, "MAX_CONTENT_LENGTH": 40 * MB,
        "log_event": lambda message, **kwargs: app.events.append(kwargs), "request": request,
        "jsonify": jsonify, "logging": logging,
    })
    app.register_error_handler(413, handler)
    app.received = []

    def receive(**_kwargs):
        names = [(file.filename, len(file.read())) for file in request.files.getlist("file")]
        app.received.extend(names)
        return jsonify({"files": len(names)})

    for index, rule in enumerate([*limits.UPLOAD_ROUTE_RULES, "/other"]):
        app.add_url_rule(rule, f"receive_{index}", receive, methods=["POST"])
    return app


class CountingBody:
    """A request body that records how much of it the application read."""

    def __init__(self, head, filler):
        self.remaining, self.head, self.read_bytes = filler, head, 0

    def read(self, size=-1):
        size = 64 * 1024 if size is None or size < 0 else size
        chunk = self.head[:size]
        self.head = self.head[len(chunk):]
        if not chunk:
            chunk = b"x" * min(size, self.remaining)
            self.remaining -= len(chunk)
        self.read_bytes += len(chunk)
        return chunk

    def readline(self, size=-1):
        return self.read(size)


def post_large(app, path, file_name, size):
    head = (
        "--b\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{file_name}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode()
    body = CountingBody(head, size)
    # Set on the environ itself: EnvironBuilder replaces a multipart boundary with its own.
    environ = EnvironBuilder(path=path, method="POST").get_environ()
    environ.update({
        "wsgi.input": body, "CONTENT_LENGTH": str(len(head) + size),
        "CONTENT_TYPE": "multipart/form-data; boundary=b",
    })
    response = app.response_class(*run_wsgi_app(app, environ, buffered=True))
    return response, body


def test_an_over_ceiling_request_is_refused_unread(upload_app):
    for path in ("/upload", "/api/documents/upload", "/other"):
        response, body = post_large(upload_app, path, "data.json", 41 * MB)
        assert response.status_code == 413 and response.is_json
        assert response.get_json() == {
            "error": "This request is larger than the 40 MB the application accepts.",
            "code": "request_too_large", "limit_mb": 40,
        }
        assert body.read_bytes == 0
    assert upload_app.received == []
    assert upload_app.events[0]["extra"]["code"] == "request_too_large"


def test_a_chat_upload_over_the_admin_limit_is_refused_unread(upload_app):
    upload_app.stored["max_file_size_mb"] = 5
    response, body = post_large(upload_app, "/upload", "data.json", 20 * MB)
    assert response.status_code == 413
    payload = response.get_json()
    assert payload["code"] == "file_too_large" and payload["limit_mb"] == 5
    assert "The upload limit is 5 MB." in payload["error"]
    assert body.read_bytes == 0


@pytest.mark.parametrize("rule", list(limits.UPLOAD_ROUTE_RULES))
def test_a_file_stops_at_its_own_limit_on_every_upload_route(upload_app, rule):
    upload_app.stored["upload_limit_picture_mb"] = 2
    path = re.sub(r"<\w+>", "scope-1", rule)
    response, body = post_large(upload_app, path, "photo.png", 20 * MB)
    assert response.status_code == 413
    assert response.get_json()["error"] == (
        '"photo.png" is too large. Pictures over 2 MB can\'t be previewed or read by image analysis.'
    )
    assert body.read_bytes < 3 * MB
    assert upload_app.received == []


def test_several_files_within_their_limits_are_received_whole(upload_app):
    upload_app.stored["max_file_size_mb"] = 2
    files = [(BytesIO(b"a" * (2 * MB)), "one.json"), (BytesIO(b"b" * MB), "two.json"), (BytesIO(b""), "empty.json")]
    response = upload_app.test_client().post("/api/documents/upload", data={"file": files})
    assert response.status_code == 200
    assert upload_app.received == [("one.json", 2 * MB), ("two.json", MB), ("empty.json", 0)]


def test_other_routes_keep_only_the_ceiling(upload_app):
    upload_app.stored["max_file_size_mb"] = 1
    response = upload_app.test_client().post("/other", data={"file": (BytesIO(b"a" * (2 * MB)), "one.json")})
    assert response.status_code == 200


def test_every_document_upload_route_is_listed():
    declared = set()
    for path in APP_ROOT.glob("route_*.py"):
        source = path.read_text(encoding="utf-8")
        declared |= set(re.findall(r"""route\(['"]([^'"]*documents/upload|/upload)['"]""", source))
    assert declared == set(limits.UPLOAD_ROUTE_RULES)


def test_app_applies_the_ceiling_and_request_class():
    source = (APP_ROOT / "app.py").read_text(encoding="utf-8")
    assert "app.request_class = UploadLimitedRequest" in source
    assert "app.config['MAX_CONTENT_LENGTH'] = MAX_CONTENT_LENGTH" in source
    assert "app.extensions[UPLOAD_SETTINGS_EXTENSION] = get_request_settings" in source
    assert "@app.errorhandler(413)" in source


def test_both_pickers_refuse_with_the_server_message():
    logic = Path(__file__).parent / "test_support" / "upload_size_limits_probe.mjs"
    cases = [
        ("report.docx", 620 * MB), ("report.docx", 500 * MB), ("report.docx", 500 * MB + 1),
        ("data.json", 6000 * MB), ("photo.PNG", 65 * MB), ("noextension", 5001 * MB),
    ]
    settings = {**DEFAULTS, "upload_limit_raster_mb": 900}
    payload = {
        "limits": limits.build_upload_size_limits(settings),
        "cases": [
            {"name": name, "size": size, "target": "workspace", "expected": limits.upload_size_refusal(name, size, settings)}
            for name, size in [*cases, ("map.tif", 65 * MB), ("map.TIFF", 901 * MB)]
        ] + [
            # A chat reads every TIFF as a picture.
            {"name": name, "size": size, "target": "chat",
             "expected": limits.upload_size_refusal(name, size, settings, georeferenced=False)}
            for name, size in [*cases, ("map.tif", 65 * MB), ("map.tif", 64 * MB)]
        ],
    }
    assert [case["expected"] is None for case in payload["cases"] if case["name"] == "map.tif"] == [True, False, True]
    result = subprocess.run(
        ["node", str(logic)], input=json.dumps(payload), capture_output=True, text=True, timeout=60, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
