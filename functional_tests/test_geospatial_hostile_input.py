#!/usr/bin/env python3
# test_geospatial_hostile_input.py
"""
Functional test for hostile and damaged map files (#2272).
Version: 1.0.366
Implemented in: 1.0.366

This test ensures that archive bombs, unsafe archive paths, XML entities, active GeoPackage content and
oversized or damaged files are refused with a message for the person who uploaded the file.
"""

import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

TEST_ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(TEST_ROOT), str(TEST_ROOT.parent / "application" / "single_app")]

import sqlite3  # noqa: E402
import stat  # noqa: E402
import struct  # noqa: E402
import time  # noqa: E402
import zipfile  # noqa: E402

import shapefile  # noqa: E402

import functions_geospatial_convert as convert  # noqa: E402
from test_support import map_files  # noqa: E402

PLACEMARK = "<Placemark><Point><coordinates>1,2</coordinates></Point></Placemark>"


class HostileInputTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.bundle = map_files.shapefile_members("a", shapefile.POINT, [("point", (1, 2), "x")], epsg=4326)

    def refused(self, name, message, content=None, **options):
        path = self.directory / name
        if content is not None:
            path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
        with self.assertRaisesRegex(convert.GeospatialConversionError, message):
            convert.convert_vector_file(str(path), name, **options)

    def refused_zip(self, members, message, name="a.zip", **options):
        map_files.write_zip(self.directory / name, members)
        self.refused(name, message, **options)

    def test_unsafe_archive_paths(self):
        for name in ("../a.txt", "x/../../a.txt", "/etc/a.txt", "C:/a.txt", "x\\a.txt"):
            with self.subTest(name=name):
                path = self.directory / "a.zip"
                with zipfile.ZipFile(path, "w") as archive:
                    for member, content in self.bundle.items():
                        archive.writestr(member, content)
                    entry = zipfile.ZipInfo("placeholder")
                    entry.filename = name
                    archive.writestr(entry, b"x")
                self.refused("a.zip", "unsafe path")

    def test_links_nested_archives_duplicates_and_too_many_entries(self):
        link = zipfile.ZipInfo("link.shp")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        with zipfile.ZipFile(self.directory / "a.zip", "w") as archive:
            archive.writestr(link, "/etc/passwd")
        self.refused("a.zip", "holds a link")
        self.refused_zip({**self.bundle, "inner.zip": b"PK"}, "another archive")
        self.refused_zip({**self.bundle, "A.SHP": b"x"}, "two files named")
        self.refused_zip({**self.bundle, **{f"{n}.txt": b"" for n in range(61)}}, "the most allowed is 64")
        self.refused_zip({f"{n:0200}.txt": b"" for n in range(5000)}, "lists too many files")

    def test_encrypted_and_damaged_archives(self):
        path = map_files.write_zip(self.directory / "a.zip", self.bundle)
        content = bytearray(path.read_bytes())
        content[content.index(b"PK\x01\x02") + 8] |= 1
        self.refused("a.zip", "password protected", bytes(content))
        self.refused("a.zip", "file listing is missing", path.read_bytes()[:40])

    def test_unzipped_size_and_ratio_are_counted_while_reading(self):
        self.refused_zip({**self.bundle, "a.dbf": b"\x00" * 3_000_000}, "more than 1 MB once unzipped", max_unpacked_bytes=1024 * 1024)
        self.refused_zip({**self.bundle, "a.dbf": b"\x00" * 12_000_000}, "more than 100 times its size")
        # The header understates the size; the bytes that come out are what counts.
        path = map_files.write_zip(self.directory / "b.zip", {**self.bundle, "a.dbf": b"\x00" * 3_000_000})
        content = path.read_bytes().replace(struct.pack("<I", 3_000_000), struct.pack("<I", 10))
        self.refused("b.zip", "damaged|once unzipped", content, max_unpacked_bytes=1024 * 1024)
        self.refused_zip({"doc.kml": map_files.KML.format(PLACEMARK + " " * 3_000_000)}, "once unzipped", "a.kmz", max_unpacked_bytes=1024 * 1024)

    def test_archives_without_a_usable_map(self):
        self.refused_zip({"notes.txt": "hello"}, "This zip is not a shapefile bundle. Expected .shp, .shx and .dbf files.")
        self.refused_zip({"doc.kml": "x"}, "Rename it to .kmz")
        self.refused_zip({name: data for name, data in self.bundle.items() if name != "a.dbf"}, "a.shp is missing a.dbf")
        self.refused_zip({"a.txt": "x"}, "holds no KML document", "a.kmz")

    def test_xml_entities_are_refused(self):
        local_file = self.directory / "local.txt"
        local_file.write_text("private", encoding="utf-8")
        external = f'<!DOCTYPE kml [<!ENTITY x SYSTEM "{local_file.as_uri()}">]>'
        laughs = '<!DOCTYPE kml [<!ENTITY a "ha"><!ENTITY b "&a;&a;&a;&a;">]>'
        for declaration, entity in ((external, "x"), (laughs, "b")):
            with self.subTest(entity=entity):
                self.refused("a.kml", "damaged or can't be read", f"{declaration}<kml><Placemark><name>&{entity};</name></Placemark></kml>")

    def test_a_network_link_is_not_followed(self):
        with unittest.mock.patch("socket.socket", side_effect=AssertionError("no network")):
            self.refused("a.kml", r"no points, lines or polygons.*network links, not followed \(1\)", map_files.KML.format(
                "<NetworkLink><Link><href>http://example.com/a.kml</href></Link></NetworkLink>"))

    def test_geopackage_views_virtual_tables_and_triggers(self):
        layer = {"plots": (4326, [(map_files.wkb_point(1, 2), "a")])}
        map_files.write_geopackage(self.directory / "v.gpkg", layer, """
            CREATE VIEW sneaky AS SELECT * FROM plots;
            INSERT INTO gpkg_contents VALUES ('sneaky', 'features', 4326);
            INSERT INTO gpkg_geometry_columns VALUES ('sneaky', 'geom', 'POINT', 4326, 0, 0);""")
        self.refused("v.gpkg", "'sneaky' in the GeoPackage is not an ordinary table")
        map_files.write_geopackage(self.directory / "w.gpkg", layer, """
            CREATE VIRTUAL TABLE search USING fts5(geom);
            INSERT INTO gpkg_contents VALUES ('search', 'features', 4326);""")
        self.refused("w.gpkg", "'search' in the GeoPackage is not an ordinary table")
        path = map_files.write_geopackage(self.directory / "t.gpkg", layer)
        connection = convert._open_geopackage(path, convert._Collector(1024 * 1024))
        self.addCleanup(connection.close)
        with self.assertRaises(sqlite3.OperationalError):
            connection.execute("DELETE FROM plots")

    def test_geopackage_time_limit(self):
        map_files.write_geopackage(self.directory / "slow.gpkg", {
            "plots": (4326, [(map_files.wkb_point(1, 2), str(n)) for n in range(20_000)])})
        start = time.monotonic()
        with unittest.mock.patch.object(convert, "GEOPACKAGE_TIME_LIMIT_SECONDS", -1):
            self.refused("slow.gpkg", "took too long to read")
        self.assertLess(time.monotonic() - start, 30)

    def test_damaged_geometry_and_text_totals(self):
        damaged = {
            "header": b"GP\x00\x0f" + b"\x00" * 30,
            "count": map_files.gpkg_geometry(4326, struct.pack("<BII", 1, 2, 2 ** 31)),
            "short": map_files.gpkg_geometry(4326, b"\x01\x01"),
            "depth": map_files.gpkg_geometry(4326, struct.pack("<BII", 1, 7, 1) * 40),
        }
        for name, blob in damaged.items():
            with self.subTest(name=name):
                map_files.write_geopackage(self.directory / f"{name}.gpkg", {"plots": (4326, [(blob, "a")])})
                self.refused(f"{name}.gpkg", "damaged geometry|nests geometry too deeply")
        map_files.write_geopackage(self.directory / "text.gpkg", {
            "plots": (4326, [(map_files.wkb_point(1, 2), "x" * 400_000)] * 4)})
        self.refused("text.gpkg", "more than 1 MB of attribute text", max_unpacked_bytes=1024 * 1024)

    def test_feature_and_position_limits(self):
        line = "<Placemark><LineString><coordinates>1,2 3,4 5,6</coordinates></LineString></Placemark>"
        for limit, value, message in (
            ("MAX_FEATURES", 2, "more than 2 features"),
            ("MAX_VERTICES", 8, "more than 8 positions, the most one file"),
            ("MAX_FEATURE_VERTICES", 2, "Feature 1 has more than 2 positions"),
        ):
            with self.subTest(limit=limit), unittest.mock.patch.object(convert, limit, value):
                self.refused("a.kml", message, map_files.KML.format(line * 3))

    def test_content_must_match_the_extension(self):
        gpx = '<gpx xmlns="http://www.topografix.com/GPX/1/1"/>'
        self.refused("a.kml", "named .kml but holds a GPX document", gpx)
        self.refused("a.gpx", "named .gpx but holds something else", b"\x00\x01\x02")
        self.refused("a.kml", "another kind of XML", "<html/>")
        self.refused("a.zip", "named .zip but holds something else", "plain text")
        connection = sqlite3.connect(self.directory / "a.gpkg")
        connection.execute("CREATE TABLE t (x)")
        connection.commit()
        connection.close()
        self.refused("a.gpkg", "SQLite database that is not a GeoPackage")

    def test_damaged_shapefile_is_refused_not_raised(self):
        for suffix in (".shp", ".dbf", ".shx"):
            with self.subTest(suffix=suffix):
                self.refused_zip({**self.bundle, f"a{suffix}": self.bundle[f"a{suffix}"][:50]}, "damaged|rows|no points")
        self.refused_zip({**self.bundle, "a.prj": "not a system"}, "coordinate system in a.prj can't be read")


if __name__ == "__main__":
    outcome = unittest.main(exit=False, verbosity=2).result
    sys.exit(0 if outcome.wasSuccessful() else 1)
