#!/usr/bin/env python3
# test_geojson_upload_support.py
"""
Functional test for GeoJSON upload support.
Version: 1.0.399
Implemented in: 1.0.338

This test ensures that .geojson files are accepted by the workspace and chat upload
paths, are validated as RFC 7946 GeoJSON, are indexed as a file summary plus
per-feature records with exact coordinates, keep the raw file when Enhanced
Citations is on, and reach process_geospatial from the shared upload dispatch. It also
ensures that the document record gets the shared geospatial fields, and that every
file-type list in the application either holds geojson or is excluded here with a reason.
"""

import ast
import copy
import json
import logging
import re
import sys
import tempfile
import unittest
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

TEST_ROOT = Path(__file__).resolve().parent
REPO_ROOT = TEST_ROOT.parent
APP_ROOT = REPO_ROOT / "application" / "single_app"
sys.path.insert(0, str(APP_ROOT))

import functions_coordinate_systems as coordinate_systems  # noqa: E402
import functions_geojson as geojson  # noqa: E402
import functions_geospatial_convert as geospatial  # noqa: E402
from public_errors import PublicValueError, public_error_message  # noqa: E402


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
            json.dumps({"type": ["Point"]}): "root type is ['Point']",
            json.dumps({"type": "Feature", "geometry": {"type": {}}}): "feature.geometry.type is {}",
            json.dumps({"type": "Point", "coordinates": [10 ** 400, 1]}): "geometry.coordinates has longitude 1000",
            '{"type": "Point", "coordinates": [' + "9" * 5000 + ', 1]}': "too many digits",
            '{"type": "Point", "coordinates": ' + "[" * 200000 + "]" * 200000 + "}": "nested too deeply",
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


class GeoJsonDocumentMetadataTests(unittest.TestCase):
    def test_metadata_holds_the_four_shared_fields(self):
        metadata = geojson.geojson_document_metadata(geojson.summarize_geojson(FLOOD_AREA))
        self.assertEqual(metadata, {
            "geo_bbox": [-121.05, 41.99, -120.98, 42.03],
            "geo_feature_count": 3,
            "geo_geometry_types": ["LineString", "Point", "Polygon"],
            "geo_crs": "EPSG:4326",
        })

    def test_null_geometry_is_counted_but_not_a_geometry_type(self):
        document = {"type": "FeatureCollection", "features": [{"type": "Feature", "geometry": None, "properties": None}]}
        metadata = geojson.geojson_document_metadata(geojson.summarize_geojson(document))
        self.assertIsNone(metadata["geo_bbox"])
        self.assertEqual(metadata["geo_feature_count"], 1)
        self.assertEqual(metadata["geo_geometry_types"], [])


# File-type lists that leave geojson out on purpose. A list that starts to accept it moves
# out of this table; a new list has to accept it or be added here with a reason.
EXCLUDED_FILE_TYPE_LISTS = {
    ("config.py", "BASE_ALLOWED_EXTENSIONS"): "geojson has its own set, GEOSPATIAL_EXTENSIONS",
    ("route_frontend_chats.py", "CHAT_WORKSPACE_UPLOAD_EXTENSIONS"): "geojson joins through GEOSPATIAL_EXTENSIONS",
    ("functions_m365_extraction.py", "_TEXT_EXTENSIONS"): "Microsoft 365 file extraction does not read GeoJSON yet",
}


@lru_cache(maxsize=1)
def file_type_lists():
    """Return (module, name, extensions) for each literal in the app that lists general file types."""
    found = []
    for path in sorted(APP_ROOT.rglob("*.py")):
        source_text = path.read_text(encoding="utf-8", errors="replace")
        if not all(word in source_text for word in ("json", "xml", "txt")):
            continue
        for statement in ast.walk(ast.parse(source_text)):
            if not isinstance(statement, (ast.Assign, ast.If)):
                continue
            is_assignment = isinstance(statement, ast.Assign)
            name = getattr(statement.targets[0], "id", "") if is_assignment else "condition"
            for node in ast.walk(statement.value if is_assignment else statement.test):
                if not isinstance(node, (ast.Set, ast.List, ast.Tuple)):
                    continue
                extensions = {
                    item.value.lstrip(".") for item in node.elts
                    if isinstance(item, ast.Constant) and isinstance(item.value, str)
                }
                if {"json", "xml"} <= extensions and extensions & {"txt", "log", "html"}:
                    found.append((path.relative_to(APP_ROOT).as_posix(), name, extensions))
    return found


class GeoJsonListAgreementTests(unittest.TestCase):
    def test_every_server_file_type_list_accepts_geojson_or_is_excluded(self):
        found = {(module, name): extensions for module, name, extensions in file_type_lists()}
        for required in (
            ("content_screening/document_scans.py", "condition"),
            ("functions_mixed_source_orchestration.py", "NARRATIVE_SOURCE_EXTENSIONS"),
            ("functions_workflow_document_selection.py", "FILE_TYPES"),
        ):
            self.assertIn(required, found)
        for key, extensions in found.items():
            with self.subTest(list=key):
                if key in EXCLUDED_FILE_TYPE_LISTS:
                    self.assertNotIn("geojson", extensions, "remove this list from EXCLUDED_FILE_TYPE_LISTS")
                else:
                    self.assertIn("geojson", extensions, "add geojson, or exclude the list with a reason")
        self.assertEqual(set(EXCLUDED_FILE_TYPE_LISTS) - set(found), set())

    def test_browser_file_type_lists_accept_geojson(self):
        v2_root = REPO_ROOT / "application" / "v2_ui" / "src"
        expected = {
            v2_root / "lib" / "chatUploads.ts": r"CHAT_UPLOAD_ACCEPT = \[[^\]]*'geojson'",
            v2_root / "lib" / "workflowDocumentSelection.ts": r"DOCUMENT_FILE_TYPES = \[[^\]]*'geojson'",
            v2_root / "components" / "documents" / "documentPresentation.tsx": r"\bgeojson: MapPin\b",
            APP_ROOT / "templates" / "chats.html": r'id="file-input" accept="[^"]*\.geojson,',
            APP_ROOT / "templates" / "group_workspaces.html": r"\bgeojson: 'bi-geo-alt'",
            APP_ROOT / "static" / "js" / "workspace" / "workspace-documents.js": r"\bgeojson: 'bi-geo-alt'",
            APP_ROOT / "static" / "js" / "public" / "public_workspace.js": r"\bgeojson: 'bi-geo-alt'",
        }
        for path, pattern in expected.items():
            with self.subTest(file=path.name):
                self.assertRegex(path.read_text(encoding="utf-8"), re.compile(pattern))

    def test_workflow_file_types_match_between_server_and_browser(self):
        server = next(extensions for _, name, extensions in file_type_lists() if name == "FILE_TYPES")
        source_text = (
            REPO_ROOT / "application" / "v2_ui" / "src" / "lib" / "workflowDocumentSelection.ts"
        ).read_text(encoding="utf-8")
        browser = re.search(r"DOCUMENT_FILE_TYPES = \[([^\]]*)\]", source_text).group(1)
        self.assertEqual(set(re.findall(r"'([a-z0-9]+)'", browser)), server)


class MapFormatListAgreementTests(unittest.TestCase):
    """Every list that takes geojson takes the other map formats too (#2272)."""

    FORMATS = {"kml", "kmz", "gpx", "gpkg", "zip"}
    # Read as text before processing. The other formats are screened from their index text.
    NOT_TEXT = ("content_screening/document_scans.py", "condition")

    def test_server_lists(self):
        self.assertEqual(config_namespace()["GEOSPATIAL_EXTENSIONS"], self.FORMATS | {"geojson"})
        self.assertEqual(set(geospatial.SOURCE_LABELS), self.FORMATS | {"geojson"})
        for module, name, extensions in file_type_lists():
            if "geojson" in extensions and (module, name) != self.NOT_TEXT:
                with self.subTest(module=module, name=name):
                    self.assertLessEqual(self.FORMATS, extensions)

    def test_browser_lists(self):
        v2_root = REPO_ROOT / "application" / "v2_ui" / "src"
        icon = r"(?m)^\s+{}: 'bi-geo-alt'"
        files = {
            v2_root / "lib" / "chatUploads.ts": r"CHAT_UPLOAD_ACCEPT = \[[^\]]*'{}'",
            v2_root / "components" / "documents" / "documentPresentation.tsx": r"(?m)^\s+{}: (?:MapPin|FileArchive)",
            APP_ROOT / "templates" / "chats.html": r'id="file-input" accept="[^"]*\.{},',
            APP_ROOT / "templates" / "group_workspaces.html": icon,
            APP_ROOT / "static" / "js" / "workspace" / "workspace-documents.js": icon,
            APP_ROOT / "static" / "js" / "public" / "public_workspace.js": icon,
        }
        for path, pattern in files.items():
            text = path.read_text(encoding="utf-8")
            for extension in sorted(self.FORMATS):
                with self.subTest(file=path.name, extension=extension):
                    self.assertRegex(text, re.compile(pattern.format(extension)))

    def test_every_format_runs_through_the_shared_processor(self):
        namespace = GeoJsonUploadPathTests()
        with self.assertRaisesRegex(Exception, "flood.kml can't be used: The file is named .kml but holds something else"):
            namespace.run_process_geojson("not xml", True, "flood.kml")
        result, saved, blob_uploads, updates = namespace.run_process_geojson(
            "<kml><Placemark><name>Gate</name><Point><coordinates>1,2</coordinates></Point></Placemark></kml>", True, "flood.kml")
        self.assertEqual(result[0], 2)
        self.assertIn("KML file: flood.kml", saved[0]["page_text_content"])
        self.assertIn('properties: {"name":"Gate"}', saved[1]["page_text_content"])
        self.assertEqual(blob_uploads[0]["blob_filename"], "flood.kml")
        self.assertEqual(next(item for item in updates if "geo_layers" in item)["geo_layers"][0]["name"], "flood")


class GeoJsonUploadPathTests(unittest.TestCase):
    def test_extension_is_allowed_and_listed_for_workspaces(self):
        namespace = config_namespace()
        for filename in ("area.geojson", "AREA.GEOJSON"):
            self.assertTrue(namespace["allowed_file"](filename))
        categories = namespace["get_allowed_extension_categories"]()
        geo = next(category for category in categories if category["name"].startswith("Maps and geospatial data"))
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
        route_text = path.read_text(encoding="utf-8")
        branch = route_text[route_text.index("elif file_ext_nodot in GEOSPATIAL_EXTENSIONS:"):route_text.index("elif file_ext_nodot == 'json':")]
        self.assertIn("convert_vector_file(", branch)
        self.assertIn("effective_upload_limit(filename, settings).max_bytes", branch)
        self.assertIn("render_geojson_text(", branch)
        self.assertIn("public_error_message(e,", branch)
        self.assertIn("400", branch)
        chats_template = (APP_ROOT / "templates" / "chats.html").read_text(encoding="utf-8")
        self.assertIn(".json,.geojson,", chats_template)
        v2_uploads = (REPO_ROOT / "application" / "v2_ui" / "src" / "lib" / "chatUploads.ts").read_text(encoding="utf-8")
        self.assertIn("'json', 'geojson',", v2_uploads)
        self.assertIn("['application/geo+json', 'geojson']", v2_uploads)
        orchestration = (APP_ROOT / "functions_mixed_source_orchestration.py").read_text(encoding="utf-8")
        self.assertIn('".geojson"', orchestration)

    def test_chat_rejection_names_the_failing_member(self):
        with self.assertRaises(geojson.GeoJsonValidationError) as raised:
            geojson.load_geojson_text(json.dumps({"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1]]]}))
        self.assertIn("geometry.coordinates[0]", public_error_message(raised.exception, "fallback"))

    def run_process_geojson(self, document, enhanced_citations, file_name="flood.geojson"):
        saved = []
        blob_uploads = []
        self.features_kept = []
        namespace = {
            "logging": logging,
            "convert_vector_file": geospatial.convert_vector_file,
            "conversion_document_metadata": geospatial.conversion_document_metadata,
            "conversion_summary_lines": geospatial.conversion_summary_lines,
            "effective_upload_limit": lambda name, settings: SimpleNamespace(max_bytes=100 * 1024 * 1024),
            "build_geojson_chunks": geojson.build_geojson_chunks,
            "summarize_geojson": geojson.summarize_geojson,
            "geojson_document_metadata": geojson.geojson_document_metadata,
            "PublicValueError": PublicValueError,
            "CoordinateSystemNeededError": geospatial.CoordinateSystemNeededError,
            "assigned_coordinate_system_fields": coordinate_systems.assigned_coordinate_system_fields,
            "get_document_metadata": lambda **kwargs: {},
            "get_settings": lambda: {"enable_extract_meta_data": False},
            "get_chunk_size_config": lambda settings: {"json": {"value": 4000, "unit": "characters"}},
            "upload_to_blob": lambda **kwargs: blob_uploads.append(kwargs),
            # What it keeps is covered by test_geospatial_feature_store.py.
            "_store_map_features": lambda data, document_id, *_args: self.features_kept.append((data["type"], document_id)),
            "save_chunks": lambda **kwargs: saved.append(kwargs) or {"total_tokens": 5, "model_deployment_name": "embed"},
            "log_event": lambda *args, **kwargs: None,
        }
        load_functions(APP_ROOT / "functions_documents.py", ["process_geospatial"], namespace)
        updates = []
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / file_name
            path.write_text(document if isinstance(document, str) else json.dumps(document), encoding="utf-8")
            result = namespace["process_geospatial"](
                document_id="document-1", user_id="user-1", temp_file_path=str(path),
                original_filename=file_name, enable_enhanced_citations=enhanced_citations,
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
        self.assertEqual(self.features_kept, [("FeatureCollection", "document-1")])
        self.assertIn({"number_of_pages": 2}, updates)
        fields = next(update for update in updates if "geo_bbox" in update)
        self.assertLessEqual(geojson.geojson_document_metadata(geojson.summarize_geojson(FLOOD_AREA)).items(), fields.items())
        self.assertEqual(fields["geo_source_format"], "GeoJSON")
        self.assertFalse(fields["geo_reprojected"])

    def test_process_geojson_without_enhanced_citations_skips_blob(self):
        _, saved, blob_uploads, _ = self.run_process_geojson(FLOOD_AREA, False)
        self.assertEqual(len(saved), 2)
        self.assertEqual(blob_uploads, [])
        self.assertEqual(self.features_kept, [])

    def test_invalid_geojson_fails_before_storage_or_indexing(self):
        with self.assertRaises(Exception) as raised:
            self.run_process_geojson({"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1]]]}, True)
        self.assertIn("flood.geojson is not valid GeoJSON", str(raised.exception))
        self.assertIn("rings must be closed", str(raised.exception))

    def test_upload_dispatch_routes_geojson_to_its_processor(self):
        source_text = (APP_ROOT / "functions_documents.py").read_text(encoding="utf-8")
        dispatch = source_text[source_text.index("elif file_ext.lstrip('.') in GEOSPATIAL_EXTENSIONS:"):source_text.index("elif file_ext == '.json':")]
        self.assertIn("process_geospatial(", dispatch)
        self.assertIn("processor_args_without_auto_metadata", dispatch)


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=2).result
    sys.exit(0 if result.wasSuccessful() else 1)
