#!/usr/bin/env python3
# test_geojson_upload_support.py
"""
Functional test for GeoJSON upload support.
Version: 1.0.144
Implemented in: 1.0.144

This test ensures that .geojson files are accepted by the workspace and chat upload
paths, are validated as RFC 7946 GeoJSON, are indexed as a file summary plus
per-feature records with exact coordinates, keep the raw file when Enhanced
Citations is on, and reach process_geojson from the shared upload dispatch.
"""

import ast
import contextlib
import copy
import io
import json
import logging
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

TEST_ROOT = Path(__file__).resolve().parent
REPO_ROOT = TEST_ROOT.parent
APP_ROOT = REPO_ROOT / "application" / "single_app"
sys.path.insert(0, str(APP_ROOT))

import functions_geojson as geojson  # noqa: E402


FLOOD_AREA = {
    "type": "FeatureCollection",
    "exercise_label": "SYNTHETIC EXERCISE MATERIAL",
    "features": [
        {
            "type": "Feature",
            "id": "FE-FLOOD",
            "properties": {"kind": "fictional_flood_review_area", "as_of": "2026-11-15T17:00:00Z"},
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[-121.03, 42.0], [-121.0, 42.0], [-121.0, 42.03], [-121.03, 42.03], [-121.03, 42.0]]],
            },
        },
        {
            "type": "Feature",
            "id": "OBJ-W",
            "properties": {"kind": "objective"},
            "geometry": {"type": "Point", "coordinates": [-121.04, 41.99]},
        },
        {
            "type": "Feature",
            "id": "PLAN-B",
            "properties": {"kind": "candidate_track"},
            "geometry": {"type": "LineString", "coordinates": [[-121.05, 41.99], [-121.0, 41.99], [-120.98, 41.99]]},
        },
    ],
}


def load_functions(path, names, namespace):
    """Compile only the named top-level functions, so no Azure client is created."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    nodes = [copy.deepcopy(node) for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {node.name for node in nodes} == set(names)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), namespace)


def config_namespace():
    path = APP_ROOT / "config.py"
    namespace = {}
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Set):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id.endswith("EXTENSIONS"):
                    namespace[target.id] = ast.literal_eval(node.value)
    load_functions(path, ["get_allowed_extensions", "get_allowed_extension_categories"], namespace)
    namespace["ALLOWED_EXTENSIONS"] = namespace["get_allowed_extensions"](True, True)
    load_functions(APP_ROOT / "functions_documents.py", ["allowed_file"], namespace)
    return namespace


class GeoJsonValidationTests(unittest.TestCase):
    def test_root_types_are_accepted(self):
        self.assertEqual(geojson.validate_geojson(FLOOD_AREA), "FeatureCollection")
        self.assertEqual(geojson.validate_geojson(FLOOD_AREA["features"][0]), "Feature")
        self.assertEqual(geojson.validate_geojson(FLOOD_AREA["features"][1]["geometry"]), "Point")
        collection = {
            "type": "GeometryCollection",
            "geometries": [
                {"type": "MultiPoint", "coordinates": [[1, 2], [3, 4]]},
                {"type": "MultiLineString", "coordinates": [[[0, 0], [1, 1]]]},
                {"type": "MultiPolygon", "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 0]]]]},
            ],
        }
        self.assertEqual(geojson.validate_geojson(collection), "GeometryCollection")
        self.assertEqual(geojson.validate_geojson({"type": "Feature", "geometry": None, "properties": None}), "Feature")

    def test_invalid_documents_name_the_failing_member(self):
        cases = {
            "not json": "not valid JSON",
            json.dumps([1, 2]): "must be a JSON object",
            json.dumps({"type": "Topology"}): "root type is 'Topology'",
            json.dumps({"type": "FeatureCollection", "features": {}}): "features must be an array",
            json.dumps({"type": "FeatureCollection", "features": [{"type": "Feature"}]}): "features[0].geometry is required",
            json.dumps({"type": "Point", "coordinates": [10, 95]}): "latitude 95",
            json.dumps({"type": "Point", "coordinates": [500000, 4649776]}): "longitude 500000",
            json.dumps({"type": "Point", "coordinates": ["a", 1]}): "finite numbers",
            json.dumps({"type": "LineString", "coordinates": [[0, 0]]}): "at least 2 positions",
            json.dumps({"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1]]]}): "rings must be closed",
            json.dumps({"type": "Feature", "geometry": None, "properties": []}): "properties must be an object",
        }
        for text, message in cases.items():
            with self.subTest(text=text):
                with self.assertRaises(geojson.GeoJsonValidationError) as raised:
                    geojson.load_geojson_text(text)
                self.assertIn(message, str(raised.exception))

    def test_file_with_byte_order_mark_loads(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "area.geojson"
            path.write_bytes(b"\xef\xbb\xbf" + json.dumps(FLOOD_AREA).encode("utf-8"))
            self.assertEqual(geojson.load_geojson_file(path)["type"], "FeatureCollection")


class GeoJsonChunkTests(unittest.TestCase):
    def test_summary_reports_types_bbox_and_collection_members(self):
        summary = geojson.summarize_geojson(FLOOD_AREA)
        self.assertEqual(summary["feature_count"], 3)
        self.assertEqual(summary["geometry_type_counts"], {"Polygon": 1, "Point": 1, "LineString": 1})
        self.assertEqual(summary["bbox"], [-121.05, 41.99, -120.98, 42.03])
        self.assertEqual(summary["vertex_count"], 9)
        self.assertEqual(summary["property_keys"], ["kind", "as_of"])
        self.assertEqual(summary["collection_members"], {"exercise_label": "SYNTHETIC EXERCISE MATERIAL"})

    def test_chunks_carry_exact_coordinates_and_properties(self):
        chunks = geojson.build_geojson_chunks(FLOOD_AREA, "flood.geojson", 4000)
        self.assertEqual(len(chunks), 2)
        self.assertIn("Root type: FeatureCollection", chunks[0])
        self.assertIn("Bounding box [west, south, east, north]: [-121.05,41.99,-120.98,42.03]", chunks[0])
        self.assertIn("SYNTHETIC EXERCISE MATERIAL", chunks[0])
        self.assertTrue(chunks[1].startswith("GeoJSON file flood.geojson, features 1-3 of 3:"))
        self.assertIn("id: FE-FLOOD", chunks[1])
        self.assertIn('properties: {"kind":"fictional_flood_review_area","as_of":"2026-11-15T17:00:00Z"}', chunks[1])
        self.assertIn("coordinates: [[[-121.03,42.0],[-121.0,42.0],[-121.0,42.03],[-121.03,42.03],[-121.03,42.0]]]", chunks[1])
        self.assertIn("coordinates: [-121.04,41.99]", chunks[1])

    def test_features_pack_within_limit_and_oversize_geometry_keeps_its_bbox(self):
        line = [[round(-121 + index / 1000, 3), 42.0] for index in range(400)]
        document = copy.deepcopy(FLOOD_AREA)
        document["features"].append({
            "type": "Feature", "id": "LONG", "properties": {"kind": "track"},
            "geometry": {"type": "LineString", "coordinates": line},
        })
        limit = 600
        chunks = geojson.build_geojson_chunks(document, "flood.geojson", limit)
        for chunk in chunks[1:]:
            self.assertLessEqual(len(chunk), limit)
        long_chunk = next(chunk for chunk in chunks if "id: LONG" in chunk)
        self.assertIn("vertices: 400", long_chunk)
        self.assertIn("bbox [west, south, east, north]: [-121.0,42.0,-120.601,42.0]", long_chunk)
        self.assertIn("coordinates: not in this index entry", long_chunk)
        indexed = "\n".join(chunks)
        for feature_id in ("FE-FLOOD", "OBJ-W", "PLAN-B", "LONG"):
            self.assertEqual(indexed.count(f"id: {feature_id}"), 1)

    def test_bare_geometry_and_geometry_collection_render(self):
        chunks = geojson.build_geojson_chunks({"type": "Point", "coordinates": [-121.0, 42.0]}, "point.geojson", 4000)
        self.assertIn("Root type: Point", chunks[0])
        self.assertIn("coordinates: [-121.0,42.0]", chunks[1])
        collection = {"type": "GeometryCollection", "geometries": [
            {"type": "Point", "coordinates": [1, 2]},
            {"type": "LineString", "coordinates": [[1, 2], [3, 4]]},
        ]}
        text = geojson.render_geojson_text(collection, "mixed.geojson")
        self.assertIn("geometry: GeometryCollection(Point, LineString)", text)
        self.assertIn('{"type":"LineString","coordinates":[[1,2],[3,4]]}', text)


class GeoJsonUploadPathTests(unittest.TestCase):
    def test_extension_is_allowed_and_listed_for_workspaces(self):
        namespace = config_namespace()
        for filename in ("area.geojson", "AREA.GEOJSON"):
            self.assertTrue(namespace["allowed_file"](filename))
        categories = namespace["get_allowed_extension_categories"]()
        geo = next(category for category in categories if category["name"] == "Maps and geospatial data")
        self.assertIn("geojson", geo["extensions"])
        config_text = (APP_ROOT / "config.py").read_text(encoding="utf-8")
        self.assertIn("mimetypes.add_type('application/geo+json', '.geojson')", config_text)

    def test_chat_upload_accepts_geojson(self):
        namespace = config_namespace()
        path = APP_ROOT / "route_frontend_chats.py"
        node = next(
            node for node in ast.parse(path.read_text(encoding="utf-8")).body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "CHAT_WORKSPACE_UPLOAD_EXTENSIONS" for target in node.targets)
        )
        exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), namespace)
        self.assertIn("geojson", namespace["CHAT_WORKSPACE_UPLOAD_EXTENSIONS"])
        self.assertIn("elif file_ext_nodot == 'geojson':", path.read_text(encoding="utf-8"))
        chats_template = (APP_ROOT / "templates" / "chats.html").read_text(encoding="utf-8")
        self.assertIn(".json,.geojson,", chats_template)
        v2_uploads = (REPO_ROOT / "application" / "v2_ui" / "src" / "lib" / "chatUploads.ts").read_text(encoding="utf-8")
        self.assertIn("'json', 'geojson',", v2_uploads)
        self.assertIn("['application/geo+json', 'geojson']", v2_uploads)
        orchestration = (APP_ROOT / "functions_mixed_source_orchestration.py").read_text(encoding="utf-8")
        self.assertIn('".geojson"', orchestration)

    def run_process_geojson(self, document, enhanced_citations):
        saved = []
        blob_uploads = []
        namespace = {
            "logging": logging,
            "load_geojson_file": geojson.load_geojson_file,
            "build_geojson_chunks": geojson.build_geojson_chunks,
            "summarize_geojson": geojson.summarize_geojson,
            "GeoJsonValidationError": geojson.GeoJsonValidationError,
            "get_settings": lambda: {"enable_extract_meta_data": False},
            "get_chunk_size_config": lambda settings: {"json": {"value": 4000, "unit": "characters"}},
            "upload_to_blob": lambda **kwargs: blob_uploads.append(kwargs),
            "save_chunks": lambda **kwargs: saved.append(kwargs) or {"total_tokens": 5, "model_deployment_name": "embed"},
            "log_event": lambda *args, **kwargs: None,
        }
        load_functions(APP_ROOT / "functions_documents.py", ["process_geojson"], namespace)
        updates = []
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "flood.geojson"
            path.write_text(document if isinstance(document, str) else json.dumps(document), encoding="utf-8")
            result = namespace["process_geojson"](
                document_id="document-1", user_id="user-1", temp_file_path=str(path),
                original_filename="flood.geojson", enable_enhanced_citations=enhanced_citations,
                update_callback=lambda **kwargs: updates.append(kwargs), group_id="group-1",
            )
        return result, saved, blob_uploads, updates

    def test_process_geojson_saves_chunks_and_keeps_raw_file(self):
        result, saved, blob_uploads, updates = self.run_process_geojson(FLOOD_AREA, True)
        self.assertEqual(result, (2, 10, "embed"))
        self.assertEqual([chunk["page_number"] for chunk in saved], [1, 2])
        self.assertTrue(all(chunk["group_id"] == "group-1" for chunk in saved))
        self.assertIn("Root type: FeatureCollection", saved[0]["page_text_content"])
        self.assertEqual(len(blob_uploads), 1)
        self.assertEqual(blob_uploads[0]["blob_filename"], "flood.geojson")
        self.assertEqual(blob_uploads[0]["group_id"], "group-1")
        self.assertIn({"number_of_pages": 2}, updates)

    def test_process_geojson_without_enhanced_citations_skips_blob(self):
        _, saved, blob_uploads, _ = self.run_process_geojson(FLOOD_AREA, False)
        self.assertEqual(len(saved), 2)
        self.assertEqual(blob_uploads, [])

    def test_invalid_geojson_fails_before_storage_or_indexing(self):
        with self.assertRaises(Exception) as raised:
            self.run_process_geojson({"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1]]]}, True)
        self.assertIn("flood.geojson is not valid GeoJSON", str(raised.exception))
        self.assertIn("rings must be closed", str(raised.exception))

    def test_upload_dispatch_routes_geojson_to_its_processor(self):
        source_text = (APP_ROOT / "functions_documents.py").read_text(encoding="utf-8")
        dispatch = source_text[source_text.index("elif file_ext == '.geojson':"):source_text.index("elif file_ext == '.json':")]
        self.assertIn("process_geojson(", dispatch)
        self.assertIn("processor_args_without_auto_metadata", dispatch)


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=2).result
    sys.exit(0 if result.wasSuccessful() else 1)
