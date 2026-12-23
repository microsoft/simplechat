#!/usr/bin/env python3
# test_geospatial_coordinate_system_choice.py
"""
Functional test for choosing the coordinate system of a map file that declares none.
Version: 1.0.399
Implemented in: 1.0.399

This test ensures that a map file without a coordinate system waits for a person instead of failing
or being guessed at, that its source is kept, that the choice is checked for each workspace and read
back by the processor, that a choice that doesn't fit returns the document to waiting, and that the
choice is never offered for a map record or for a file that declares its own system.
"""

import json
import logging
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from flask import Flask

TEST_ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(TEST_ROOT), str(TEST_ROOT.parent / "application" / "single_app")]

import functions_coordinate_systems as systems  # noqa: E402
import functions_geojson as geojson  # noqa: E402
import functions_geospatial_convert as convert  # noqa: E402
from functions_group_document_policy import group_document_actions  # noqa: E402
from functions_public_document_policy import public_document_actions  # noqa: E402
from public_errors import PublicLookupError, PublicValueError  # noqa: E402
from test_support import map_files  # noqa: E402
from test_support.app_source import module_stub, run_definitions  # noqa: E402

UTM_18N = "EPSG:32618"
# A point in Pennsylvania, in UTM zone 18N metres.
EASTING, NORTHING = 485000, 4405000
HELD = {
    "id": "doc-1", "user_id": "user-1", "file_name": "plots.gpkg", "version": 1, "_etag": "etag-1",
    "status": "Coordinate system needed", "percentage_complete": 0, "blob_path": "user-1/plots.gpkg",
    "geo_crs_state": "needed",
}


def undeclared_geopackage(directory, x=EASTING, y=NORTHING):
    path = Path(directory) / "plots.gpkg"
    map_files.write_geopackage(path, {"plots": (0, [(map_files.wkb_point(x, y), "a")])})
    return path


class ConverterTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def test_a_shapefile_without_a_prj_reports_its_layer_and_raw_extent(self):
        path = self.directory / "wells.zip"
        shapes = [(EASTING, NORTHING), (EASTING + 10, NORTHING + 20)]
        map_files.write_zip(path, map_files.shapefile_members(
            "wells", convert.shapefile.POINT, [("point", shape, "a") for shape in shapes],
        ))
        with self.assertRaises(convert.CoordinateSystemNeededError) as raised:
            convert.convert_vector_file(path, "wells.zip")
        self.assertEqual(raised.exception.layers, ["wells"])
        self.assertEqual(raised.exception.extent, [EASTING, NORTHING, EASTING + 10, NORTHING + 20])
        self.assertIn("Add the .prj file", str(raised.exception))

    def test_geojson_with_a_linked_crs_reports_its_extent(self):
        path = self.directory / "plots.geojson"
        path.write_text(json.dumps({
            "type": "FeatureCollection", "crs": {"type": "link", "properties": {"href": "https://example.test/crs"}},
            "features": [{"type": "Feature", "properties": {}, "geometry": {"type": "LineString", "coordinates": [[5, 9], [7, 2]]}}],
        }), encoding="utf-8")
        with self.assertRaises(convert.CoordinateSystemNeededError) as raised:
            convert.convert_vector_file(path, path.name)
        self.assertEqual(raised.exception.extent, [5, 2, 7, 9])

    def test_a_geopackage_without_extent_columns_still_waits(self):
        with self.assertRaises(convert.CoordinateSystemNeededError) as raised:
            convert.convert_vector_file(undeclared_geopackage(self.directory), "plots.gpkg")
        self.assertIsNone(raised.exception.extent)
        self.assertEqual(raised.exception.layers, ["plots"])

    def test_the_chosen_system_places_the_file(self):
        data, details = convert.convert_vector_file(
            undeclared_geopackage(self.directory), "plots.gpkg", assigned_crs=UTM_18N,
        )
        longitude, latitude = data["features"][0]["geometry"]["coordinates"]
        self.assertAlmostEqual(longitude, -75.1754, places=3)
        self.assertAlmostEqual(latitude, 39.7950, places=3)
        self.assertTrue(details["assigned_crs_used"])

    def test_a_choice_that_does_not_fit_asks_again(self):
        with self.assertRaises(convert.CoordinateSystemNeededError) as raised:
            convert.convert_vector_file(undeclared_geopackage(self.directory), "plots.gpkg", assigned_crs="EPSG:4326")
        self.assertIn("doesn't fit the file", raised.exception.note)

    def test_a_declared_system_ignores_a_choice(self):
        path = self.directory / "plots.gpkg"
        map_files.write_geopackage(path, {"plots": (4326, [(map_files.wkb_point(-75, 40), "a")])})
        _data, details = convert.convert_vector_file(path, path.name, assigned_crs=UTM_18N)
        self.assertFalse(details["assigned_crs_used"])


class CatalogueTests(unittest.TestCase):
    def test_search_by_code_name_and_area(self):
        self.assertEqual(systems.search_coordinate_systems("32618")[0]["name"], "WGS 84 / UTM zone 18N")
        self.assertEqual(systems.search_coordinate_systems(" epsg:26918 ")[0]["code"], "EPSG:26918")
        names = [entry["name"] for entry in systems.search_coordinate_systems("utm 18N")]
        self.assertEqual(names[0], "WGS 84 / UTM zone 18N")
        self.assertLessEqual(len(names), systems.MAX_RESULTS)
        self.assertTrue(systems.search_coordinate_systems("pennsylvania"))
        self.assertEqual(systems.search_coordinate_systems("no such system"), [])
        self.assertEqual(systems.search_coordinate_systems("")[0]["code"], "EPSG:4326")

    def test_only_listed_systems_are_accepted(self):
        for code in ("", None, "EPSG:0", "ESRI:102100", "4979", "+proj=utm +zone=18", "٤٣٢٦"):
            with self.subTest(code=code), self.assertRaises(PublicValueError):
                systems.find_coordinate_system(code)

    def test_placement_says_where_a_choice_puts_the_file(self):
        extent = [480000, 4400000, 490000, 4410000]
        placed = systems.place_extent(UTM_18N, extent)
        for value, expected in zip(placed["bounds"], (-75.234, 39.750, -75.117, 39.840)):
            self.assertAlmostEqual(value, expected, places=2)
        self.assertIs(placed["inside_area"], True)
        self.assertIsNone(systems.place_extent("EPSG:4326", extent)["bounds"])
        # Pennsylvania's grid numbers read in a British system land outside Great Britain.
        self.assertIs(systems.place_extent("EPSG:27700", [480000, 4400000, 490000, 4410000])["inside_area"], False)
        for bad in (None, [1, 2, 3], [1, 2, 3, "4"], [5, 0, 1, 1], [0, 0, float("nan"), 1], [True, 0, 1, 1]):
            with self.subTest(extent=bad), self.assertRaises(PublicValueError):
                systems.place_extent(UTM_18N, bad)


class EligibilityTests(unittest.TestCase):
    CASES = (
        ({}, True),
        ({"geo_crs_state": "assigned", "status": "Processing complete"}, True),
        ({"geo_crs_state": "assigned", "status": "Error: the search index is unavailable"}, True),
        ({"geo_crs_state": "", "status": "Processing complete"}, False),
        ({"geo_crs_state": None}, False),
        ({"status": "Queued for processing"}, False),
        ({"blob_path": None}, False),
        ({"is_current_version": False}, False),
        ({"document_kind": "artifact", "artifact_type": "map"}, False),
    )

    def test_only_a_file_that_waits_or_was_chosen_for(self):
        for change, expected in self.CASES:
            with self.subTest(change=change):
                self.assertIs(systems.coordinate_system_can_be_chosen({**HELD, **change}), expected)

    def test_group_and_public_actions(self):
        common = dict(
            available=True, source_available=True, reprocess_supported=False, extraction_supported=False,
            cleanup_allowed=True, download_enabled=False, current_revision=True,
        )
        settings = {"enable_group_workspaces": True, "enable_public_workspaces": True}
        for change, offered in self.CASES:
            for role, may_manage in (("Owner", True), ("DocumentManager", True), ("User", False)):
                for status, open_for_it in (("active", True), ("upload_disabled", True), ("locked", False)):
                    with self.subTest(change=change, role=role, status=status):
                        expected = offered and may_manage and open_for_it
                        group = group_document_actions(
                            {**HELD, "group_id": "g", **change}, {"id": "g", "status": status}, role, settings,
                            source_download_allowed=False, **common,
                        )
                        public = public_document_actions(
                            {**HELD, "public_workspace_id": "w", **change}, {"id": "w", "status": status}, role, settings,
                            **common,
                        )
                        self.assertIs("set_coordinate_system" in group, expected)
                        self.assertIs("set_coordinate_system" in public, expected)

    def test_a_group_that_a_document_is_shared_with_may_not_choose(self):
        actions = group_document_actions(
            {**HELD, "group_id": "other", "shared_group_ids": ["g,approved"]}, {"id": "g", "status": "active"}, "Owner",
            {"enable_group_workspaces": True}, available=True, source_available=True, reprocess_supported=False,
            extraction_supported=False, cleanup_allowed=False, source_download_allowed=False, download_enabled=False,
            current_revision=True,
        )
        self.assertNotIn("set_coordinate_system", actions)


class ProcessorTests(unittest.TestCase):
    def run_processor(self, *, record=None, enhanced=False, blob_client=True, screening=None):
        saved, uploads, updates = [], [], []
        namespace = {
            "logging": logging, "log_event": lambda *args, **kwargs: None,
            "convert_vector_file": convert.convert_vector_file,
            "conversion_document_metadata": convert.conversion_document_metadata,
            "conversion_summary_lines": convert.conversion_summary_lines,
            "CoordinateSystemNeededError": convert.CoordinateSystemNeededError,
            "coordinate_system_hold": systems.coordinate_system_hold,
            "assigned_coordinate_system_fields": systems.assigned_coordinate_system_fields,
            "build_geojson_chunks": geojson.build_geojson_chunks, "summarize_geojson": geojson.summarize_geojson,
            "geojson_document_metadata": geojson.geojson_document_metadata,
            "effective_upload_limit": lambda name, settings: SimpleNamespace(max_bytes=100 * 1024 * 1024),
            "get_settings": lambda: {}, "get_chunk_size_config": lambda settings: {},
            "get_document_metadata": lambda **kwargs: record or {},
            "current_extraction": lambda document_id: screening, "PUBLICATION_BINDING": "generated_artifact_publication_binding",
            "CLIENTS": {"storage_account_office_docs_client": object()} if blob_client else {},
            "upload_to_blob": lambda **kwargs: uploads.append(kwargs),
            "save_chunks": lambda **kwargs: saved.append(kwargs) or {},
        }
        run_definitions("functions_documents.py", {"process_geospatial"}, namespace)
        with tempfile.TemporaryDirectory() as directory:
            try:
                namespace["process_geospatial"](
                    document_id="doc-1", user_id="user-1", temp_file_path=str(undeclared_geopackage(directory)),
                    original_filename="plots.gpkg", enable_enhanced_citations=enhanced,
                    update_callback=lambda **kwargs: updates.append(kwargs),
                )
                error = None
            except Exception as raised:
                error = raised
        return error, saved, uploads, {key: value for update in updates for key, value in update.items()}

    def test_an_undeclared_file_is_kept_and_waits(self):
        for enhanced in (False, True):
            with self.subTest(enhanced=enhanced):
                error, saved, uploads, _fields = self.run_processor(enhanced=enhanced, blob_client=not enhanced)
                self.assertIsInstance(error, systems.DocumentWaitingError)
                self.assertEqual(error.fields["status"], "Coordinate system needed")
                self.assertEqual(error.fields["geo_crs_state"], "needed")
                self.assertEqual(error.fields["geo_crs_layers"], ["plots"])
                self.assertLess(error.fields["percentage_complete"], 100)
                self.assertEqual(saved, [])
                self.assertEqual([upload["mark_enhanced_citations"] for upload in uploads], [enhanced])

    def test_it_is_refused_where_it_could_not_wait(self):
        for case in (
            {"blob_client": False}, {"screening": object()},
            {"record": {"generated_artifact_publication_binding": {"id": "p"}}},
        ):
            with self.subTest(case=case):
                error, saved, uploads, _fields = self.run_processor(**case)
                self.assertNotIsInstance(error, systems.DocumentWaitingError)
                self.assertIn("plots.gpkg can't be used: No coordinate system is declared.", str(error))
                self.assertEqual((saved, uploads), ([], []))

    def test_the_recorded_choice_is_used(self):
        error, saved, uploads, fields = self.run_processor(record={"geo_assigned_crs": UTM_18N})
        self.assertIsNone(error)
        self.assertTrue(saved)
        self.assertEqual(uploads, [])
        self.assertEqual(fields["geo_crs_state"], "assigned")
        self.assertIn("EPSG:32618", fields["geo_source_crs"])

    def test_a_refused_choice_waits_again_with_the_reason(self):
        error, _saved, _uploads, _fields = self.run_processor(record={"geo_assigned_crs": "EPSG:4326"})
        self.assertIsInstance(error, systems.DocumentWaitingError)
        self.assertIn("doesn't fit the file", error.fields["geo_crs_note"])


class OldFeatureTests(unittest.TestCase):
    """Features kept in the old positions must not outlive the system that placed them."""

    def remove(self, document, error=None):
        deleted, updates = [], []

        def delete_blob(path):
            deleted.append(path)
            if error:
                raise error

        container = SimpleNamespace(delete_blob=delete_blob)
        namespace = run_definitions("functions_documents.py", {"delete_map_features"}, {
            "_get_blob_container_name": lambda **kwargs: "user-documents",
            "_get_blob_service_client": lambda: SimpleNamespace(get_container_client=lambda name: container),
            "update_document": lambda **fields: updates.append(fields),
        })
        namespace["delete_map_features"](document, "user-1")
        return deleted, updates

    def test_the_kept_features_and_their_paths_are_removed(self):
        document = {**HELD, "geo_features_blob_path": "f", "geo_features_index_path": "i"}
        missing = RuntimeError("gone")
        missing.status_code = 404
        for error in (None, missing):
            deleted, updates = self.remove(document, error)
            self.assertEqual(deleted, ["f", "i"])
            self.assertEqual(updates[0]["geo_features_blob_path"], "")
            self.assertEqual(updates[0]["geo_features_index_path"], "")
        self.assertEqual(self.remove(HELD), ([], []))

    def test_paths_stay_when_the_features_could_not_be_removed(self):
        with self.assertRaises(RuntimeError):
            self.remove({**HELD, "geo_features_blob_path": "f"}, RuntimeError("storage is down"))


class ServiceTests(unittest.TestCase):
    """The three workspaces' rules, the queued job, and what the job does with the stored file."""

    def setUp(self):
        self.records = {"doc-1": dict(HELD)}
        self.calls = []
        self.updates = []
        self.submitted = []
        self.actions = ["set_coordinate_system"]
        self.context_error = None
        self.stale = False

        def require_context(user_id, scope_id, operation):
            self.calls.append((user_id, scope_id, operation))
            if self.context_error:
                raise self.context_error

        def update_document(**fields):
            if self.stale and fields.get("strict"):
                error = RuntimeError("changed")
                error.status_code = 409
                raise error
            self.updates.append(fields)
            self.records["doc-1"].update({key: value for key, value in fields.items() if key.startswith("geo_") or key == "status"})

        ignore = lambda *args, **kwargs: None  # noqa: E731
        stubs = {
            "functions_documents": module_stub(
                "functions_documents",
                _download_document_source_to_temp_file=lambda document, **kwargs: self.calls.append("download") or "source.gpkg",
                _process_document_upload_background_impl=lambda **kwargs: self.calls.append(("process", kwargs)),
                delete_document_chunks=lambda document_id, **kwargs: self.calls.append(("delete", kwargs)),
                delete_map_features=lambda document, user_id, **kwargs: self.calls.append(("features", document["id"], kwargs)),
                get_document_metadata=lambda document_id, user_id: self.records.get(document_id),
                update_document=update_document,
            ),
            "functions_group_document_access": module_stub(
                "functions_group_document_access", require_group_document_management_context=require_context,
                read_group_document_record=lambda document_id: self.records[document_id],
                get_group_document_actions=lambda *args: self.actions,
            ),
            "functions_public_document_access": module_stub(
                "functions_public_document_access", require_public_document_management_context=require_context,
                read_public_document_record=lambda document_id: self.records[document_id],
                get_public_document_actions=lambda *args: self.actions,
            ),
            "utils_cache": module_stub(
                "utils_cache", invalidate_group_search_cache=ignore, invalidate_personal_search_cache=ignore,
                invalidate_public_workspace_search_cache=ignore,
            ),
        }
        patcher = patch.dict(sys.modules, stubs)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(sys.modules.pop, "functions_document_coordinate_system", None)
        sys.modules.pop("functions_document_coordinate_system", None)
        import functions_document_coordinate_system as service
        self.service = service
        self.executor = SimpleNamespace(submit_stored=lambda key, job, **kwargs: self.submitted.append((key, job, kwargs)))

    def choose(self, scope="personal", scope_id="", user_id="user-1", code=UTM_18N):
        return self.service.set_document_coordinate_system(user_id, scope, scope_id, "doc-1", code, self.executor)

    def test_a_personal_choice_is_recorded_and_queued(self):
        receipt = self.choose()
        self.assertEqual(receipt["coordinate_system"]["code"], UTM_18N)
        self.assertEqual(self.updates[0]["geo_assigned_crs"], UTM_18N)
        self.assertEqual(self.updates[0]["expected_etag"], "etag-1")
        self.assertEqual(len(self.submitted), 1)
        # The document is being processed now, so a second choice is refused.
        with self.assertRaises(PublicValueError):
            self.choose()

    def test_who_may_choose(self):
        with self.assertRaises(PublicLookupError):
            self.choose(user_id="someone-else")
        for scope, field in (("group", "group_id"), ("public", "public_workspace_id")):
            with self.subTest(scope=scope):
                self.records["doc-1"] = {**HELD, field: "space-1"}
                self.choose(scope, "space-1", user_id="manager")
                self.assertIn(("manager", "space-1", "reprocess"), self.calls)
                self.records["doc-1"] = {**HELD, field: "another"}
                with self.assertRaises(PublicLookupError):
                    self.choose(scope, "space-1")
                self.records["doc-1"] = {**HELD, field: "space-1"}
                self.actions = []
                with self.assertRaises(PublicValueError):
                    self.choose(scope, "space-1")
                self.actions = ["set_coordinate_system"]

    def test_nothing_is_queued_when_the_choice_is_not_saved(self):
        self.stale = True
        with self.assertRaises(RuntimeError):
            self.choose()
        self.stale = False
        with self.assertRaises(PublicValueError):
            self.choose(code="EPSG:1")
        self.assertEqual(self.submitted, [])

    def test_the_job_reads_the_stored_file_again(self):
        self.choose()
        _key, job, arguments = self.submitted[0]
        job(**arguments)
        self.assertEqual(self.calls[0], "download")
        self.assertEqual(self.calls[1], ("delete", {}))
        self.assertEqual(self.calls[2], ("features", "doc-1", {}))
        name, processed = self.calls[3]
        self.assertEqual((name, processed["original_filename"], processed["temp_file_path"]), ("process", "plots.gpkg", "source.gpkg"))
        processed["operation_guard"]()
        self.records["doc-1"]["geo_assigned_crs"] = "EPSG:4326"
        with self.assertRaises(PublicValueError):
            processed["operation_guard"]()

    def test_a_job_whose_file_is_gone_leaves_the_choice_open(self):
        self.choose()
        with patch.object(self.service, "_download_document_source_to_temp_file", side_effect=FileNotFoundError("private path")):
            _key, job, arguments = self.submitted[0]
            job(**arguments)
        record = self.records["doc-1"]
        self.assertTrue(record["status"].startswith("Error: The stored file could not be read."))
        self.assertNotIn("private path", record["status"])
        self.assertTrue(systems.coordinate_system_can_be_chosen(record))


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.error = None

        def set_system(*arguments):
            self.requests.append(arguments[:5])
            if self.error:
                raise self.error
            return {"document_id": arguments[3]}

        passthrough = lambda function: function  # noqa: E731
        stubs = {
            "functions_authentication": module_stub(
                "functions_authentication", get_current_user_id=lambda: "user-1", login_required=passthrough,
                user_required=passthrough,
            ),
            "functions_document_coordinate_system": module_stub(
                "functions_document_coordinate_system", SCOPE_GROUP="group", SCOPE_PERSONAL="personal", SCOPE_PUBLIC="public",
                set_document_coordinate_system=set_system,
            ),
            "functions_route_errors": module_stub("functions_route_errors", log_route_exception=lambda *args, **kwargs: None),
            "functions_settings": module_stub("functions_settings", enabled_required=lambda setting: passthrough),
            "swagger_wrapper": module_stub(
                "swagger_wrapper", get_auth_security=lambda: [], swagger_route=lambda **kwargs: passthrough,
            ),
        }
        patcher = patch.dict(sys.modules, stubs)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(sys.modules.pop, "route_backend_coordinate_systems", None)
        sys.modules.pop("route_backend_coordinate_systems", None)
        from route_backend_coordinate_systems import register_route_backend_coordinate_systems
        app = Flask(__name__)
        app.extensions["executor"] = object()
        register_route_backend_coordinate_systems(app)
        self.client = app.test_client()

    def test_each_workspace_has_its_own_address(self):
        for url, expected in (
            ("/api/documents/doc-1/coordinate-system", ("user-1", "personal", "", "doc-1", UTM_18N)),
            ("/api/groups/g-1/documents/doc-1/coordinate-system", ("user-1", "group", "g-1", "doc-1", UTM_18N)),
            ("/api/public-workspaces/w-1/documents/doc-1/coordinate-system", ("user-1", "public", "w-1", "doc-1", UTM_18N)),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.post(url, json={"code": UTM_18N}).status_code, 202)
                self.assertEqual(self.requests[-1], expected)

    def test_refusals_are_stated_and_private_errors_are_not(self):
        url = "/api/documents/doc-1/coordinate-system"
        changed = RuntimeError("etag detail")
        changed.status_code = 412
        for error, status in (
            (PublicValueError("Choose one."), 400), (PublicLookupError("Not found."), 404), (changed, 409),
            (RuntimeError("account detail"), 500),
        ):
            with self.subTest(error=error):
                self.error = error
                response = self.client.post(url, json={"code": UTM_18N})
                self.assertEqual(response.status_code, status)
                self.assertNotIn("detail", response.get_json()["error"])
        self.error = None
        for body in (None, [], {}, {"code": UTM_18N, "geo_crs_state": ""}):
            self.assertEqual(self.client.post(url, json=body).status_code, 400)

    def test_search_and_placement(self):
        found = self.client.get("/api/coordinate-systems?q=32618").get_json()["coordinate_systems"]
        self.assertEqual(found[0]["code"], UTM_18N)
        self.assertEqual(self.client.get(f"/api/coordinate-systems?q={'x' * 101}").status_code, 400)
        placed = self.client.post("/api/coordinate-systems/placement", json={"code": UTM_18N, "extent": [480000, 4400000, 490000, 4410000]})
        self.assertTrue(placed.get_json()["inside_area"])
        self.assertEqual(self.client.post("/api/coordinate-systems/placement", json={"code": UTM_18N, "extent": "x"}).status_code, 400)


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=2).result
    sys.exit(0 if result.wasSuccessful() else 1)
