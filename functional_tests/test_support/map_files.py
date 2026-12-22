# map_files.py
"""Small map files built in a test: shapefile bundles, KMZ archives and GeoPackages.

Version: 1.0.366
Implemented in: 1.0.366
"""

import io
import sqlite3
import struct
import zipfile

import shapefile
from pyproj import CRS

KML = '<?xml version="1.0" encoding="UTF-8"?><kml xmlns="http://www.opengis.net/kml/2.2">{}</kml>'


def write_zip(path, members):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return path


def prj(epsg):
    """The .prj text desktop GIS software writes for a system."""
    return CRS.from_epsg(epsg).to_wkt("WKT1_ESRI")


def shapefile_members(name, shape_type, shapes, epsg=None, encoding="utf-8", cpg=None):
    """The files of one shapefile. ``shapes`` holds (writer method, geometry, label) entries."""
    shp, shx, dbf = io.BytesIO(), io.BytesIO(), io.BytesIO()
    writer = shapefile.Writer(shp=shp, shx=shx, dbf=dbf, shapeType=shape_type, encoding=encoding)
    writer.field("label", "C", 40)
    writer.field("size", "N", 10, 2)
    for method, geometry, label in shapes:
        getattr(writer, method)(*geometry)
        writer.record(label, 1.5)
    writer.close()
    members = {f"{name}.shp": shp.getvalue(), f"{name}.shx": shx.getvalue(), f"{name}.dbf": dbf.getvalue()}
    if epsg:
        members[f"{name}.prj"] = prj(epsg)
    if cpg:
        members[f"{name}.cpg"] = cpg
    return members


def gpkg_geometry(srs_id, wkb):
    return b"GP\x00\x01" + struct.pack("<i", srs_id) + wkb


def wkb_point(x, y):
    return struct.pack("<BIdd", 1, 1, x, y)


def wkb_line(positions):
    return struct.pack("<BII", 1, 2, len(positions)) + b"".join(struct.pack("<dd", *position) for position in positions)


def wkb_polygon(rings):
    body = b"".join(
        struct.pack("<I", len(ring)) + b"".join(struct.pack("<dd", *position) for position in ring) for ring in rings
    )
    return struct.pack("<BII", 1, 3, len(rings)) + body


def wkb_collection(code, members):
    return struct.pack("<BII", 1, code, len(members)) + b"".join(members)


def write_geopackage(path, layers, extra_sql=""):
    """``layers`` maps a table name to (srs_id, [(wkb or None, label), ...])."""
    connection = sqlite3.connect(path)
    connection.executescript("""
        PRAGMA application_id = 1196444487;
        CREATE TABLE gpkg_spatial_ref_sys (srs_name TEXT, srs_id INTEGER PRIMARY KEY, organization TEXT,
            organization_coordsys_id INTEGER, definition TEXT);
        CREATE TABLE gpkg_contents (table_name TEXT PRIMARY KEY, data_type TEXT, srs_id INTEGER);
        CREATE TABLE gpkg_geometry_columns (table_name TEXT, column_name TEXT, geometry_type_name TEXT,
            srs_id INTEGER, z INTEGER, m INTEGER);
        INSERT INTO gpkg_spatial_ref_sys VALUES ('Undefined', 0, 'NONE', 0, 'undefined');
        INSERT INTO gpkg_spatial_ref_sys VALUES ('WGS 84', 4326, 'EPSG', 4326, '');
        INSERT INTO gpkg_spatial_ref_sys VALUES ('UTM 18N', 26918, 'EPSG', 26918, '');
    """)
    for table, (srs_id, rows) in layers.items():
        connection.execute(f'CREATE TABLE "{table}" (fid INTEGER PRIMARY KEY, geom BLOB, label TEXT, photo BLOB)')
        connection.execute("INSERT INTO gpkg_contents VALUES (?, 'features', ?)", (table, srs_id))
        connection.execute("INSERT INTO gpkg_geometry_columns VALUES (?, 'geom', 'GEOMETRY', ?, 0, 0)", (table, srs_id))
        for wkb, label in rows:
            blob = None if wkb is None else wkb if wkb[:2] == b"GP" else gpkg_geometry(srs_id, wkb)
            connection.execute(f'INSERT INTO "{table}" (geom, label, photo) VALUES (?, ?, ?)', (blob, label, b"\x00\x01"))
    connection.executescript(extra_sql)
    connection.commit()
    connection.close()
    return path
