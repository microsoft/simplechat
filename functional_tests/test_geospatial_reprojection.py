#!/usr/bin/env python3
# test_geospatial_reprojection.py
"""
Functional test for coordinate systems of uploaded map files (#2272).
Version: 1.0.366
Implemented in: 1.0.366

This test ensures that coordinates in another system land in the right place in WGS 84, that the
conversion is recorded, that PROJ stays off the network, and that a system is never guessed.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

TEST_ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(TEST_ROOT), str(TEST_ROOT.parent / "application" / "single_app")]

import pyproj  # noqa: E402
import shapefile  # noqa: E402

import functions_geojson as geojson  # noqa: E402
import functions_geospatial_convert as convert  # noqa: E402
from test_support import map_files  # noqa: E402

METRE = 1 / 111_000  # degrees of latitude


class ReprojectionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def shapefile_point(self, x, y, epsg, **options):
        path = self.directory / f"p{epsg}.zip"
        map_files.write_zip(path, map_files.shapefile_members("p", shapefile.POINT, [("point", (x, y), "a")], epsg=epsg))
        data, details = convert.convert_vector_file(str(path), path.name, **options)
        return data["features"][0]["geometry"]["coordinates"], details

    def geojson_file(self, document, **options):
        path = self.directory / "d.geojson"
        path.write_text(json.dumps(document), encoding="utf-8")
        return convert.convert_vector_file(str(path), path.name, **options)

    def test_projection_on_the_same_datum_is_exact(self):
        # The central meridian of UTM zone 18 is 75 W; 4649776.22 m north is 42 N.
        (longitude, latitude), details = self.shapefile_point(500000, 4649776.22, 32618)
        self.assertAlmostEqual(longitude, -75.0, delta=0.01 * METRE)
        self.assertAlmostEqual(latitude, 42.0, delta=0.01 * METRE)
        self.assertEqual(details["source_crs"], "WGS 84 / UTM zone 18N (EPSG:32618)")

    def test_state_plane_in_feet(self):
        # New York Long Island zone: the false origin, 984250 US survey feet east, is 74 W, 40 deg 10 min N.
        (longitude, latitude), _ = self.shapefile_point(984250.0, 0.0, 2263)
        self.assertAlmostEqual(longitude, -74.0, delta=5 * METRE)
        self.assertAlmostEqual(latitude, 40 + 10 / 60, delta=5 * METRE)

    def test_older_datum_shift_is_applied_and_its_accuracy_recorded(self):
        # Meades Ranch, the NAD27 origin: 39 13 26.686 N, 98 32 30.506 W in NAD27;
        # its published NAD83 position is 39 13 26.71220 N, 98 32 31.74604 W.
        (longitude, latitude), details = self.shapefile_point(-(98 + 32 / 60 + 30.506 / 3600), 39 + 13 / 60 + 26.686 / 3600, 4267)
        self.assertAlmostEqual(longitude, -(98 + 32 / 60 + 31.74604 / 3600), delta=12 * METRE)
        self.assertAlmostEqual(latitude, 39 + 13 / 60 + 26.71220 / 3600, delta=12 * METRE)
        self.assertTrue(details["reprojected"])
        self.assertIn("NAD27 to WGS 84", details["transformation"])
        self.assertGreater(details["accuracy_m"], 0)

    def test_network_is_off(self):
        self.assertFalse(pyproj.network.is_network_enabled())

    def test_geopackage_layers_use_their_own_systems(self):
        path = self.directory / "two.gpkg"
        map_files.write_geopackage(path, {
            "utm": (26918, [(map_files.wkb_point(500000, 4649776.22), "a")]),
            "geo": (4326, [(map_files.wkb_point(-75, 42), "b")]),
        })
        data, details = convert.convert_vector_file(str(path), path.name)
        for feature in data["features"]:
            self.assertAlmostEqual(feature["geometry"]["coordinates"][0], -75, delta=3 * METRE)
            self.assertAlmostEqual(feature["geometry"]["coordinates"][1], 42, delta=3 * METRE)
        self.assertEqual(details["source_crs"], "NAD83 / UTM zone 18N (EPSG:26918), WGS 84 (EPSG:4326)")

    def test_geojson_that_names_a_system_is_converted(self):
        data, details = self.geojson_file({
            "type": "FeatureCollection", "bbox": [500000, 4649776, 500000, 4649776],
            "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::32618"}},
            "features": [{"type": "Feature", "bbox": [1, 2, 3, 4], "properties": None, "geometry": {
                "type": "LineString", "coordinates": [[500000, 4649776.22, 7], [500000, 4649776.22]]}}],
        })
        first = data["features"][0]["geometry"]["coordinates"][0]
        self.assertAlmostEqual(first[0], -75, places=6)
        self.assertEqual(first[2], 7)
        self.assertNotIn("crs", data)
        self.assertNotIn("bbox", data)
        self.assertNotIn("bbox", data["features"][0])
        self.assertTrue(details["reprojected"])

    def test_geojson_in_wgs84_is_left_as_it_is(self):
        for member in (None, {"type": "name", "properties": {"name": "urn:ogc:def:crs:OGC:1.3:CRS84"}},
                       {"type": "name", "properties": {"name": "EPSG:4326"}}):
            with self.subTest(member=member):
                document = {"type": "Point", "coordinates": [-75.123456789012, 42]}
                if member:
                    document["crs"] = member
                data, details = self.geojson_file(document)
                self.assertEqual(data["coordinates"], [-75.123456789012, 42])
                self.assertFalse(details["reprojected"])

    def test_undeclared_systems_are_refused(self):
        undeclared = map_files.write_zip(self.directory / "bare.zip", map_files.shapefile_members(
            "bare", shapefile.POINT, [("point", (1, 2), "a")]))
        with self.assertRaises(convert.GeospatialConversionError) as raised:
            convert.convert_vector_file(str(undeclared), "bare.zip")
        self.assertEqual(str(raised.exception), "No coordinate system is declared. Add the .prj file and upload again.")
        for srs_id in (0, -1, 999):
            path = self.directory / f"u{srs_id}.gpkg"
            map_files.write_geopackage(path, {"plots": (srs_id, [(map_files.wkb_point(1, 2), "a")])})
            with self.subTest(srs_id=srs_id), self.assertRaisesRegex(
                    convert.GeospatialConversionError, "No coordinate system is declared. Set one for layer 'plots'"):
                convert.convert_vector_file(str(path), path.name)
        with self.assertRaisesRegex(convert.GeospatialConversionError, "No coordinate system is declared"):
            self.geojson_file({"type": "Point", "coordinates": [1, 2], "crs": {"type": "link", "properties": {"href": "http://example.com"}}})

    def test_an_assigned_system_applies_only_where_none_is_declared(self):
        bare = map_files.write_zip(self.directory / "bare.zip", map_files.shapefile_members(
            "bare", shapefile.POINT, [("point", (500000, 4649776.22), "a")]))
        data, _ = convert.convert_vector_file(str(bare), "bare.zip", assigned_crs="EPSG:32618")
        self.assertAlmostEqual(data["features"][0]["geometry"]["coordinates"][0], -75, places=6)
        (longitude, _), _ = self.shapefile_point(500000, 4649776.22, 32618, assigned_crs="EPSG:32617")
        self.assertAlmostEqual(longitude, -75, places=6)

    def test_a_wrong_system_is_named_in_the_refusal(self):
        with self.assertRaisesRegex(convert.GeospatialConversionError, r"WGS 84 \(EPSG:4326\), which is probably wrong"):
            self.shapefile_point(500000, 4649776, 4326)
        with self.assertRaisesRegex(convert.GeospatialConversionError, "stated coordinate system is probably wrong"):
            self.shapefile_point(1e12, 1e12, 32618)
        for name in ("EPSG:999999", "my local grid"):
            with self.subTest(name=name), self.assertRaisesRegex(convert.GeospatialConversionError, "not a known|isn't recognised"):
                self.geojson_file({"type": "Point", "coordinates": [1, 2], "crs": {"type": "name", "properties": {"name": name}}})

    def test_malformed_geojson_still_names_the_failing_member(self):
        with self.assertRaisesRegex(geojson.GeoJsonValidationError, "features must be an array"):
            self.geojson_file({"type": "FeatureCollection", "features": 3, "crs": {"type": "name", "properties": {"name": "EPSG:4326"}}})


if __name__ == "__main__":
    outcome = unittest.main(exit=False, verbosity=2).result
    sys.exit(0 if outcome.wasSuccessful() else 1)
