#!/usr/bin/env python3
# test_geospatial_vector_formats.py
"""
Functional test for KML, KMZ, GPX, shapefile and GeoPackage upload (#2272).
Version: 1.0.359
Implemented in: 1.0.359

This test ensures that each format is read with its geometry, attributes and layers, passes the
GeoJSON validation, and reaches the index text and the document record.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

TEST_ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(TEST_ROOT), str(TEST_ROOT.parent / "application" / "single_app")]

import shapefile  # noqa: E402

import functions_geojson as geojson  # noqa: E402
import functions_geospatial_convert as convert  # noqa: E402
from test_support import map_files  # noqa: E402

OUTER = [(0, 0), (0, 10), (10, 10), (10, 0), (0, 0)]
HOLE = [(2, 2), (4, 2), (4, 4), (2, 4), (2, 2)]
OTHER = [(20, 0), (20, 5), (25, 5), (25, 0), (20, 0)]


class MapFileTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def convert(self, name, content=None, **options):
        path = self.directory / name
        if content is not None:
            path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
        data, details = convert.convert_vector_file(str(path), name, **options)
        self.assertEqual(geojson.validate_geojson(data), "FeatureCollection")
        return data["features"], details

    def zipped(self, name, members, **options):
        map_files.write_zip(self.directory / name, members)
        return self.convert(name, **options)


class KmlTests(MapFileTestCase):
    DOCUMENT = map_files.KML.format("""
      <Document><name>Survey</name>
        <Style id="s"><IconStyle><Icon><href>http://example.com/icon.png</href></Icon></IconStyle></Style>
        <Placemark id="p1"><name>Café Ω</name><description><![CDATA[<b>Open</b>]]></description>
          <ExtendedData><Data name="owner"><value>Zoë</value></Data>
            <SchemaData><SimpleData name="beds">12</SimpleData></SchemaData></ExtendedData>
          <TimeStamp><when>2026-01-02</when></TimeStamp>
          <Point><coordinates>-121.5,42.25,30</coordinates></Point></Placemark>
        <Folder><name>Roads</name><Folder><name>Main</name>
          <Placemark><LineString><coordinates>1,2 3,4
            5,6</coordinates></LineString></Placemark></Folder>
          <NetworkLink><Link><href>http://example.com/other.kml</href></Link></NetworkLink></Folder>
        <Placemark><Polygon>
          <outerBoundaryIs><LinearRing><coordinates>0,0 10,0 10,10 0,10</coordinates></LinearRing></outerBoundaryIs>
          <innerBoundaryIs><LinearRing><coordinates>2,2 4,2 4,4 2,2</coordinates></LinearRing></innerBoundaryIs>
        </Polygon></Placemark>
        <Placemark><MultiGeometry><Point><coordinates>1,1</coordinates></Point>
          <Point><coordinates>2,2</coordinates></Point></MultiGeometry></Placemark>
        <Placemark><MultiGeometry><Point><coordinates>1,1</coordinates></Point>
          <LineString><coordinates>2,2 3,3</coordinates></LineString></MultiGeometry></Placemark>
        <Placemark><gx:Track xmlns:gx="http://www.google.com/kml/ext/2.2"><when>2026-01-01T00:00:00Z</when>
          <gx:coord>7 8 9</gx:coord><gx:coord>8 9 9</gx:coord></gx:Track></Placemark>
      </Document>""")

    def test_geometry_attributes_and_folders(self):
        features, details = self.convert("survey.kml", self.DOCUMENT)
        self.assertEqual(features[0]["geometry"], {"type": "Point", "coordinates": [-121.5, 42.25, 30.0]})
        self.assertEqual(features[0]["id"], "p1")
        self.assertEqual(features[0]["properties"], {
            "name": "Café Ω", "description": "<b>Open</b>", "when": "2026-01-02", "owner": "Zoë", "beds": "12",
        })
        self.assertEqual([feature["layer"] for feature in features[:3]], ["Survey", "Roads / Main", "Survey"])
        self.assertEqual(features[1]["geometry"]["coordinates"], [[1, 2], [3, 4], [5, 6]])
        rings = features[2]["geometry"]["coordinates"]
        self.assertEqual(rings, [[[0, 0], [10, 0], [10, 10], [0, 10], [0, 0]], [[2, 2], [4, 2], [4, 4], [2, 2]]])
        self.assertEqual(
            [feature["geometry"]["type"] for feature in features[3:]], ["MultiPoint", "GeometryCollection", "LineString"],
        )
        self.assertEqual(details["skipped"], ["network links, not followed (1)"])
        self.assertFalse(details["reprojected"])

    def test_kmz_reads_its_document_and_no_other_member(self):
        features, details = self.zipped("survey.kmz", {
            "files/icon.png": b"\x89PNG", "files/other.kml": "not xml", "extra.kml": "not xml", "doc.kml": self.DOCUMENT,
        })
        self.assertEqual(len(features), 6)
        self.assertEqual(details["source_format"], "KMZ")
        self.assertIn("other KML documents in the KMZ (1)", details["skipped"])

    def test_a_line_with_one_position_keeps_its_attributes(self):
        features, details = self.convert("lines.kml", map_files.KML.format(
            "<Placemark><name>short</name><LineString><coordinates>1,2</coordinates></LineString></Placemark>"
            "<Placemark><name>good</name><LineString><coordinates>1,2 3,4</coordinates></LineString></Placemark>"))
        self.assertIsNone(features[0]["geometry"])
        self.assertEqual(features[0]["properties"], {"name": "short"})
        self.assertEqual(details["skipped"], ["lines with fewer than two positions (1)"])


class GpxTests(MapFileTestCase):
    def test_waypoints_routes_and_tracks(self):
        features, details = self.convert("hike.gpx", """<gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1">
          <metadata><name>Hike</name></metadata>
          <wpt lat="46.5" lon="8.25"><ele>1200</ele><name>Hütte</name></wpt>
          <rte><name>Up</name><rtept lat="1" lon="2"/><rtept lat="3" lon="4"/></rte>
          <trk><name>Day 1</name>
            <trkseg><trkpt lat="1" lon="2"><time>2026-06-01T08:00:00Z</time></trkpt>
              <trkpt lat="1.5" lon="2.5"><time>2026-06-01T08:05:00Z</time></trkpt></trkseg>
            <trkseg><trkpt lat="5" lon="6"/><trkpt lat="7" lon="8"><time>2026-06-01T09:00:00Z</time></trkpt></trkseg>
          </trk></gpx>""")
        self.assertEqual([feature["layer"] for feature in features], ["Waypoints", "Routes", "Tracks"])
        self.assertEqual(features[0]["geometry"]["coordinates"], [8.25, 46.5, 1200.0])
        self.assertEqual(features[0]["properties"], {"name": "Hütte"})
        self.assertEqual(features[1]["geometry"], {"type": "LineString", "coordinates": [[2, 1], [4, 3]]})
        self.assertEqual(features[2]["geometry"], {
            "type": "MultiLineString", "coordinates": [[[2, 1], [2.5, 1.5]], [[6, 5], [8, 7]]],
        })
        self.assertEqual(features[2]["properties"], {
            "name": "Day 1", "start_time": "2026-06-01T08:00:00Z", "end_time": "2026-06-01T09:00:00Z",
        })
        self.assertEqual(details["source_crs"], "WGS 84 (EPSG:4326)")


class ShapefileTests(MapFileTestCase):
    def test_polygons_keep_their_holes_and_parts(self):
        members = map_files.shapefile_members(
            "data/areas", shapefile.POLYGON, [("poly", ([OUTER, HOLE, OTHER],), "two parts"), ("null", (), "empty")], epsg=4326)
        features, details = self.zipped("areas.zip", {**members, "data/areas.shp.xml": "<x/>", "__MACOSX/data/._areas.shp": b"x"})
        polygons = features[0]["geometry"]["coordinates"]
        self.assertEqual(features[0]["geometry"]["type"], "MultiPolygon")
        self.assertEqual(sorted(len(polygon) for polygon in polygons), [1, 2])
        self.assertEqual(features[0]["properties"], {"label": "two parts", "size": 1.5})
        self.assertIsNone(features[1]["geometry"])
        self.assertEqual(details["layers"], [{"name": "areas", "feature_count": 2, "geometry_types": ["MultiPolygon"]}])
        self.assertFalse(details["reprojected"])

    def test_points_lines_and_heights(self):
        members = {
            **map_files.shapefile_members("spots", shapefile.POINTZ, [("pointz", (1, 2, 30), "a")], epsg=4326),
            **map_files.shapefile_members("roads", shapefile.POLYLINE, [("line", ([[(0, 0), (1, 1)], [(2, 2), (3, 3)]],), "b")], epsg=4326),
        }
        features, details = self.zipped("bundle.zip", members)
        self.assertEqual({layer["name"] for layer in details["layers"]}, {"spots", "roads"})
        by_layer = {feature["layer"]: feature["geometry"] for feature in features}
        self.assertEqual(by_layer["spots"], {"type": "Point", "coordinates": [1.0, 2.0, 30.0]})
        self.assertEqual(by_layer["roads"]["type"], "MultiLineString")

    def test_attribute_encoding_is_declared_or_detected(self):
        cases = (("utf-8", None, "Zürich Ω"), ("latin-1", None, "Zürich"), ("cp1252", "ANSI 1252", "Zürich €"),
                 ("iso8859-2", "ISO 8859-2", "Łódź"), ("cp1251", "1251", "Москва"), ("utf-8", "UTF-8", "Łódź"))
        for index, (encoding, cpg, label) in enumerate(cases):
            with self.subTest(encoding=encoding, cpg=cpg):
                members = map_files.shapefile_members(
                    "places", shapefile.POINT, [("point", (1, 2), label)], epsg=4326, encoding=encoding, cpg=cpg)
                features, _ = self.zipped(f"places{index}.zip", members)
                self.assertEqual(features[0]["properties"]["label"], label)


class GeoPackageTests(MapFileTestCase):
    def test_two_layers_with_every_geometry_type(self):
        polygon = map_files.wkb_polygon([OUTER, HOLE])
        point, line = map_files.wkb_point(1, 2), map_files.wkb_line([(0, 0), (1, 1)])
        map_files.write_geopackage(self.directory / "town.gpkg", {
            "Bäume": (4326, [(point, "Ω"), (None, "none"), (map_files.wkb_point(float("nan"), float("nan")), "empty")]),
            "shapes": (4326, [
                (line, "line"), (polygon, "polygon"), (map_files.wkb_collection(4, [point, point]), "points"),
                (map_files.wkb_collection(5, [line]), "lines"), (map_files.wkb_collection(6, [polygon]), "polygons"),
                (map_files.wkb_collection(7, [point, line]), "mixed"), (map_files.wkb_collection(8, []), "curve"),
            ]),
        }, "INSERT INTO gpkg_contents VALUES ('photos', 'tiles', 4326);")
        features, details = self.convert("town.gpkg")
        trees = [feature for feature in features if feature["layer"] == "Bäume"]
        self.assertEqual(trees[0]["id"], 1)
        self.assertEqual(trees[0]["properties"], {"label": "Ω", "photo": "<binary, 2 bytes>"})
        self.assertEqual([tree["geometry"] is None for tree in trees], [False, True, True])
        kinds = [feature["geometry"] and feature["geometry"]["type"] for feature in features if feature["layer"] == "shapes"]
        self.assertEqual(kinds, [
            "LineString", "Polygon", "MultiPoint", "MultiLineString", "MultiPolygon", "GeometryCollection", None,
        ])
        self.assertEqual([layer["feature_count"] for layer in details["layers"]], [3, 7])
        self.assertEqual(set(details["skipped"]), {"curves and surfaces (1)", "image tile layers (1)"})


class IndexTests(MapFileTestCase):
    def test_index_text_and_document_fields_say_where_the_data_came_from(self):
        members = map_files.shapefile_members("wells", shapefile.POINT, [("point", (500000, 4649776.22), "W1")], epsg=26918)
        map_files.write_zip(self.directory / "wells.zip", members)
        data, details = convert.convert_vector_file(str(self.directory / "wells.zip"), "wells.zip")
        chunks = geojson.build_geojson_chunks(
            data, "wells.zip", 4000, details["source_format"], convert.conversion_summary_lines(details))
        self.assertIn("Shapefile file: wells.zip", chunks[0])
        self.assertIn("Source coordinate system: NAD83 / UTM zone 18N (EPSG:26918)", chunks[0])
        self.assertIn("Converted to WGS 84 with:", chunks[0])
        self.assertIn("Layers: wells (1 features)", chunks[0])
        self.assertTrue(chunks[1].startswith("Shapefile file wells.zip, feature 1 of 1:"))
        self.assertIn("layer: wells", chunks[1])
        fields = convert.conversion_document_metadata(details)
        self.assertEqual(fields["geo_source_format"], "Shapefile")
        self.assertTrue(fields["geo_reprojected"])
        self.assertEqual(fields["geo_layers"], [{"name": "wells", "feature_count": 1, "geometry_types": ["Point"]}])
        json.dumps(fields)

    def test_layer_list_on_the_document_is_bounded(self):
        details = {"source_format": "KML", "source_crs": "x", "reprojected": False, "transformation": None, "accuracy_m": None,
                   "layers": [{"name": str(n), "feature_count": 1, "geometry_types": []} for n in range(80)], "skipped": []}
        fields = convert.conversion_document_metadata(details)
        self.assertEqual((len(fields["geo_layers"]), fields["geo_layer_count"]), (50, 80))
        self.assertIn("and 30 more", convert.conversion_summary_lines(details)[0])


if __name__ == "__main__":
    outcome = unittest.main(exit=False, verbosity=2).result
    sys.exit(0 if outcome.wasSuccessful() else 1)
