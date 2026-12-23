# functions_geospatial_convert.py
"""
Read an uploaded map file and return it as GeoJSON in WGS 84.

KML, KMZ, GPX, zipped shapefiles and GeoPackages are read into one FeatureCollection whose
features name the layer they came from. Coordinates in another system are converted to WGS 84,
and the result passes the same RFC 7946 validation as an uploaded GeoJSON file. GeoJSON itself
comes through here too, because older files can name another coordinate system in ``crs``.

A file that declares no coordinate system is refused; the system is never guessed.

Uploaded files are untrusted. Archive members are read in memory with their real size counted and
are never extracted to disk, XML entities are refused, links inside a file are never followed, a
GeoPackage is opened read-only with its views and triggers off, and PROJ may not use the network.
"""

import codecs
import logging
import math
import re
import sqlite3
import stat
import struct
import time
import zipfile
from collections import Counter, OrderedDict, namedtuple
from datetime import date, datetime
from itertools import zip_longest
from pathlib import Path, PurePosixPath
from tempfile import SpooledTemporaryFile

import shapefile
from defusedxml.ElementTree import iterparse
from pyproj import CRS, Transformer
from pyproj.exceptions import ProjError
from pyproj.network import set_network_enabled

from functions_appinsights import log_event
from functions_geojson import GeoJsonValidationError, parse_geojson_file, validate_geojson
from public_errors import PublicValueError

# PROJ can download datum grids from a public host. Conversions use only what ships with it.
set_network_enabled(False)

BYTES_PER_MB = 1024 * 1024
DEFAULT_MAX_UNPACKED_BYTES = 100 * BYTES_PER_MB
MAX_FEATURES = 100_000
MAX_FEATURE_VERTICES = 1_000_000
MAX_VERTICES = 5_000_000
MAX_POLYGON_RINGS = 20_000
MAX_GEOMETRY_DEPTH = 16
MAX_LISTED_LAYERS = 50

MAX_SHAPEFILE_ZIP_ENTRIES = 64
# A KMZ carries its icons and photos beside the one document that is read.
MAX_KMZ_ENTRIES = 1000
MAX_ZIP_DIRECTORY_BYTES = 1 * BYTES_PER_MB
MAX_COMPRESSION_RATIO = 100
# Small tables full of padding compress very well, so the ratio counts only past this size.
RATIO_CHECK_FLOOR_BYTES = 10 * BYTES_PER_MB
MAX_SIDECAR_BYTES = 64 * 1024
_COPY_BYTES = 256 * 1024
_SPOOL_BYTES = 8 * BYTES_PER_MB

GEOPACKAGE_TIME_LIMIT_SECONDS = 120
_GEOPACKAGE_APPLICATION_IDS = {b"GPKG", b"GP10", b"GP11", b"GP12"}

_REPROJECT_BATCH = 50_000
# Nine decimals of a degree is about a tenth of a millimetre; the digits after it are noise.
_REPROJECTED_DECIMALS = 9

WGS84 = "EPSG:4326"
_WGS84_CRS = CRS.from_epsg(4326)

SOURCE_LABELS = {
    "geojson": "GeoJSON",
    "kml": "KML",
    "kmz": "KMZ",
    "gpx": "GPX",
    "gpkg": "GeoPackage",
    "zip": "Shapefile",
}
NO_CRS_MESSAGE = "No coordinate system is declared."

_NESTED_ARCHIVES = {".zip", ".kmz", ".gz", ".tgz", ".tar", ".7z", ".rar", ".bz2", ".xz"}


class GeospatialConversionError(PublicValueError):
    """Raised when a map file can't be converted. Written for the person who uploaded it."""


class CoordinateSystemNeededError(GeospatialConversionError):
    """The file can be used once a person names its coordinate system.

    ``extent`` is the undeclared layers' raw [min x, min y, max x, max y], or None when the file
    doesn't say. ``note`` says why a system the person already chose didn't work.
    """

    code = "coordinate_system_needed"

    def __init__(self, message, *, layers=(), extent=None, note=""):
        super().__init__(message)
        self.layers = list(layers)
        self.extent = extent
        self.note = note


# data is validated GeoJSON; details describes where it came from.
ConvertedVector = namedtuple("ConvertedVector", "data details")


def _megabytes(size):
    return f"{size / BYTES_PER_MB:g} MB"


class _Collector:
    """The features read so far, the limits they count against, and what was left out."""

    def __init__(self, max_bytes):
        self.max_bytes = max_bytes
        self.features = []
        self.skipped = Counter()
        self.vertices = 0
        self.feature_vertices = 0
        self.attribute_characters = 0
        self.source_systems = OrderedDict()
        self.operations = OrderedDict()
        self.reprojected = False
        # Layers that declare no system: (name, raw extent, what to do about it).
        self.undeclared = []
        self.used_assigned_crs = False

    def add_vertices(self, count):
        self.vertices += count
        self.feature_vertices += count
        if self.feature_vertices > MAX_FEATURE_VERTICES:
            raise GeospatialConversionError(
                f"Feature {len(self.features) + 1} has more than {MAX_FEATURE_VERTICES:,} positions, "
                "the most one feature may have. Simplify it and upload again."
            )
        if self.vertices > MAX_VERTICES:
            raise GeospatialConversionError(
                f"The file has more than {MAX_VERTICES:,} positions, the most one file may have. "
                "Split it or simplify it and upload again."
            )

    def value(self, value):
        """An attribute value as JSON holds it."""
        if isinstance(value, (datetime, date)):
            return value.isoformat()
        if isinstance(value, float):
            return value if math.isfinite(value) else None
        if isinstance(value, (bytes, bytearray, memoryview)):
            return f"<binary, {len(value)} bytes>"
        if value is None or isinstance(value, (bool, int)):
            return value
        text = str(value)
        # A damaged database can point many rows at one long value, so the total is counted.
        self.attribute_characters += len(text)
        if self.attribute_characters > self.max_bytes:
            raise GeospatialConversionError(f"The file holds more than {_megabytes(self.max_bytes)} of attribute text.")
        return text

    def add_feature(self, layer, geometry, properties, feature_id=None):
        if len(self.features) >= MAX_FEATURES:
            raise GeospatialConversionError(
                f"The file has more than {MAX_FEATURES:,} features, the most one file may have. "
                "Split it and upload again."
            )
        feature = {"type": "Feature", "layer": layer}
        if feature_id is not None:
            feature["id"] = feature_id
        feature["geometry"] = geometry
        feature["properties"] = properties
        self.features.append(feature)
        self.feature_vertices = 0


# ---------------------------------------------------------------------------
# Geometry
# ---------------------------------------------------------------------------

def _position(x, y, z=None):
    x, y = float(x), float(y)
    if not (math.isfinite(x) and math.isfinite(y)):
        raise GeospatialConversionError("The file has a position that is not a finite number.")
    if z is not None:
        z = float(z)
        if math.isfinite(z):
            return [x, y, z]
    return [x, y]


def _line(positions, collector):
    if len(positions) < 2:
        collector.skipped["lines with fewer than two positions"] += 1
        return None
    return {"type": "LineString", "coordinates": positions}


def _ring(positions):
    if positions and positions[0][:2] != positions[-1][:2]:
        positions.append(list(positions[0]))
    return positions if len(positions) >= 4 else None


def _polygon(rings, collector):
    closed = [_ring(ring) for ring in rings]
    if not closed or closed[0] is None:
        collector.skipped["polygons with fewer than three corners"] += 1
        return None
    collector.skipped["polygon holes with fewer than three corners"] += closed.count(None)
    return {"type": "Polygon", "coordinates": [ring for ring in closed if ring]}


def _combine(members):
    """One geometry for the members: a Multi type when they are alike, else a collection."""
    members = [member for member in members if member]
    if not members:
        return None
    if len(members) == 1:
        return members[0]
    kinds = {member["type"] for member in members}
    if len(kinds) == 1 and kinds <= {"Point", "LineString", "Polygon"}:
        return {"type": f"Multi{kinds.pop()}", "coordinates": [member["coordinates"] for member in members]}
    return {"type": "GeometryCollection", "geometries": members}


def _positions(geometry):
    """Every position list in a geometry, whatever its nesting. Tolerates malformed input."""
    stack = [geometry]
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            stack.append(value.get("coordinates"))
            stack.append(value.get("geometries"))
        elif isinstance(value, list):
            if len(value) >= 2 and all(
                isinstance(number, (int, float)) and not isinstance(number, bool) for number in value[:2]
            ):
                yield value
            else:
                stack.extend(item for item in value if isinstance(item, (dict, list)))


# ---------------------------------------------------------------------------
# Coordinate systems
# ---------------------------------------------------------------------------

def horizontal_crs(crs):
    """The horizontal part of a system. Heights are kept as the file stores them."""
    if crs.is_compound:
        crs = crs.sub_crs_list[0]
    return crs.to_2d()


def _crs_from_wkt(text, described):
    try:
        return horizontal_crs(CRS.from_wkt(text))
    except ProjError as exc:
        raise GeospatialConversionError(f"The coordinate system in {described} can't be read.") from exc


def _crs_from_epsg(code, described):
    try:
        return horizontal_crs(CRS.from_epsg(code))
    except ProjError as exc:
        raise GeospatialConversionError(f"{described} names EPSG:{code}, which is not a known coordinate system.") from exc


def _declared_or_assigned(crs, assigned_crs, collector, layer, read_extent, remedy):
    """The declared system, or the one a person assigned. Never a guess.

    With neither, the layer is noted and None is returned: the caller skips it, and the file is
    refused once every layer has been looked at.
    """
    if crs is not None:
        return crs
    if assigned_crs:
        collector.used_assigned_crs = True
        return _crs_from_epsg(str(assigned_crs).upper().removeprefix("EPSG:"), "The chosen coordinate system")
    collector.undeclared.append((layer, _usable_extent(read_extent()), remedy))
    return None


def _usable_extent(values):
    """Four finite, ordered numbers as [min x, min y, max x, max y], else None. The file wrote them."""
    try:
        extent = [float(value) for value in values or ()]
    except (TypeError, ValueError):
        return None
    if len(extent) != 4 or not all(map(math.isfinite, extent)) or extent[0] > extent[2] or extent[1] > extent[3]:
        return None
    return extent


def _refuse_undeclared(collector):
    if not collector.undeclared:
        return
    layers, extents, remedies = zip(*collector.undeclared)
    known = [extent for extent in extents if extent]
    raise CoordinateSystemNeededError(
        f"{NO_CRS_MESSAGE} {remedies[0]}",
        layers=layers,
        extent=[
            min(extent[0] for extent in known), min(extent[1] for extent in known),
            max(extent[2] for extent in known), max(extent[3] for extent in known),
        ] if known else None,
    )


class _UnplaceableError(GeospatialConversionError):
    """The coordinates have no position on Earth in the system they are read in."""


def _is_wgs84(crs):
    return crs.equals(_WGS84_CRS, ignore_axis_order=True)


def crs_label(crs):
    if _is_wgs84(crs):
        return f"WGS 84 ({WGS84})"  # one name for it, whichever way the file wrote it
    authority = crs.to_authority()
    return f"{crs.name} ({':'.join(authority)})" if authority else crs.name


def _convert_to_wgs84(geometries, crs, collector):
    """Rewrite every position of the geometries in WGS 84, in place."""
    label = crs_label(crs)
    collector.source_systems[label] = True
    if _is_wgs84(crs):
        return
    collector.reprojected = True
    try:
        transformer = Transformer.from_crs(crs, _WGS84_CRS, always_xy=True)
    except ProjError as exc:
        raise GeospatialConversionError(f"Coordinates in {label} can't be converted to WGS 84.") from exc

    def convert(batch):
        try:
            longitudes, latitudes = transformer.transform(
                [float(position[0]) for position in batch], [float(position[1]) for position in batch],
            )
        except (ProjError, OverflowError) as exc:
            raise _UnplaceableError(f"Coordinates in {label} can't be converted to WGS 84.") from exc
        for position, longitude, latitude in zip(batch, longitudes, latitudes):
            if not (math.isfinite(longitude) and math.isfinite(latitude)):
                raise _UnplaceableError(
                    f"Position {position[0]}, {position[1]} can't be converted from {label} to WGS 84. "
                    "The stated coordinate system is probably wrong."
                )
            position[0] = round(longitude, _REPROJECTED_DECIMALS)
            position[1] = round(latitude, _REPROJECTED_DECIMALS)
        operation = transformer.get_last_used_operation()
        name = operation.description.replace(" (with axis order normalized for visualization)", "")
        collector.operations[name] = operation.accuracy if operation.accuracy >= 0 else None

    batch = []
    for geometry in geometries:
        for position in _positions(geometry):
            batch.append(position)
            if len(batch) >= _REPROJECT_BATCH:
                convert(batch)
                batch = []
    if batch:
        convert(batch)


# ---------------------------------------------------------------------------
# Archives
# ---------------------------------------------------------------------------

def _check_zip_directory_size(path):
    """Refuse a listing too large to load, before zipfile builds an object for every entry."""
    with open(path, "rb") as handle:
        size = handle.seek(0, 2)
        handle.seek(max(0, size - 65557))
        tail = handle.read()
    start = len(tail) - 22
    if not (start >= 0 and tail[start:start + 4] == b"PK\x05\x06" and tail[-2:] == b"\x00\x00"):
        start = tail.rfind(b"PK\x05\x06")
    if start < 0 or start + 22 > len(tail):
        raise GeospatialConversionError("The zip file is damaged: its file listing is missing.")
    if tail[max(0, start - 20):start].startswith(b"PK\x06\x07"):
        raise GeospatialConversionError("The zip file uses the ZIP64 format. Zip the files again without it.")
    if struct.unpack_from("<I", tail, start + 12)[0] > MAX_ZIP_DIRECTORY_BYTES:
        raise GeospatialConversionError("The zip file lists too many files.")


def _checked_entries(archive, max_entries):
    """The archive's files, after refusing anything a map bundle has no reason to hold."""
    entries = archive.infolist()
    if len(entries) > max_entries:
        raise GeospatialConversionError(f"The zip file holds {len(entries):,} files; the most allowed is {max_entries:,}.")
    seen = set()
    files = []
    for entry in entries:
        # orig_filename is the stored name; zipfile rewrites separators in filename.
        name = entry.orig_filename
        parts = PurePosixPath(name).parts
        if "\\" in name or "\x00" in name or name.startswith("/") or ".." in parts or re.match(r"[A-Za-z]:", name):
            raise GeospatialConversionError(f"The zip file holds an unsafe path: {name[:80]!r}.")
        if stat.S_ISLNK(entry.external_attr >> 16):
            raise GeospatialConversionError(f"The zip file holds a link: {name[:80]!r}.")
        if entry.flag_bits & 0x1:
            raise GeospatialConversionError("The zip file is password protected.")
        if name.casefold() in seen:
            raise GeospatialConversionError(f"The zip file holds two files named {name[:80]!r}.")
        seen.add(name.casefold())
        if entry.is_dir() or parts[0] == "__MACOSX" or parts[-1].startswith("._"):
            continue
        if PurePosixPath(name).suffix.lower() in _NESTED_ARCHIVES:
            raise GeospatialConversionError(f"The zip file holds another archive: {name[:80]!r}. Unzip it first.")
        files.append(entry)
    return files


class _ArchiveReader:
    """Reads members into bounded temporary files, counting the bytes that really come out."""

    def __init__(self, archive, max_bytes):
        self._archive = archive
        self._max_bytes = max_bytes
        self._total = 0

    def open(self, entry, max_bytes=None):
        member_limit = max_bytes or self._max_bytes
        target = SpooledTemporaryFile(max_size=_SPOOL_BYTES)
        size = 0
        try:
            with self._archive.open(entry) as source:
                while chunk := source.read(_COPY_BYTES):
                    size += len(chunk)
                    self._total += len(chunk)
                    if size > member_limit or self._total > self._max_bytes:
                        raise GeospatialConversionError(
                            f"The zip file holds more than {_megabytes(min(member_limit, self._max_bytes))} once unzipped "
                            f"({entry.filename[:80]!r})."
                        )
                    if size > RATIO_CHECK_FLOOR_BYTES and size > MAX_COMPRESSION_RATIO * max(1, entry.compress_size):
                        raise GeospatialConversionError(
                            f"{entry.filename[:80]!r} in the zip file unzips to more than "
                            f"{MAX_COMPRESSION_RATIO} times its size."
                        )
                    target.write(chunk)
        except BaseException:
            target.close()
            raise
        target.seek(0)
        return target

    def text(self, entry):
        with self.open(entry, MAX_SIDECAR_BYTES) as handle:
            return handle.read().decode("utf-8-sig", errors="replace").strip()


# ---------------------------------------------------------------------------
# KML and GPX
# ---------------------------------------------------------------------------

def _tag(element):
    return element.tag.rsplit("}", 1)[-1] if isinstance(element.tag, str) else ""


def _child(element, name):
    return next((child for child in element if _tag(child) == name), None)


def _children(element, name):
    return [child for child in element if _tag(child) == name]


def _text(element):
    return "".join(element.itertext()).strip() if element is not None else ""


def _xml_root(handle):
    """The root element's name, or None when the file is not XML."""
    handle.seek(0)
    try:
        for _, element in iterparse(handle, events=("start",)):
            return _tag(element)
    except SyntaxError:
        return None
    finally:
        handle.seek(0)
    return None


_KML_CONTAINERS = {"kml", "Document", "Folder"}
_KML_SKIPPED = {
    "NetworkLink": "network links, not followed",
    "GroundOverlay": "image overlays",
    "ScreenOverlay": "image overlays",
    "PhotoOverlay": "image overlays",
    "Tour": "tours",
}
_KML_GEOMETRIES = {"Point", "LineString", "LinearRing", "Polygon", "MultiGeometry", "Track", "MultiTrack", "Model"}


def _kml_positions(element, collector):
    """Positions from a <coordinates> element: "lon,lat[,height]" separated by whitespace."""
    tokens = re.sub(r"\s*,\s*", ",", _text(_child(element, "coordinates"))).split()
    collector.add_vertices(len(tokens))
    positions = []
    for token in tokens:
        values = token.split(",")
        try:
            positions.append(_position(values[0], values[1], values[2] if len(values) > 2 and values[2] else None))
        except (ValueError, IndexError) as exc:
            if isinstance(exc, GeospatialConversionError):
                raise
            raise GeospatialConversionError(f"The KML has a position that can't be read: {token[:40]!r}.") from exc
    return positions


def _kml_geometry(element, collector, depth=0):
    if depth > MAX_GEOMETRY_DEPTH:
        raise GeospatialConversionError("The KML nests geometry too deeply to read.")
    kind = _tag(element)
    if kind == "Point":
        positions = _kml_positions(element, collector)
        if not positions:
            collector.skipped["points with no position"] += 1
            return None
        return {"type": "Point", "coordinates": positions[0]}
    if kind in {"LineString", "LinearRing"}:
        return _line(_kml_positions(element, collector), collector)
    if kind == "Polygon":
        boundaries = _children(element, "outerBoundaryIs")[:1] + _children(element, "innerBoundaryIs")
        rings = [ring for boundary in boundaries for ring in _children(boundary, "LinearRing")]
        return _polygon([_kml_positions(ring, collector) for ring in rings], collector)
    if kind == "Track":
        positions = []
        for coordinate in _children(element, "coord"):
            values = _text(coordinate).split()
            if len(values) >= 2:
                collector.add_vertices(1)
                positions.append(_position(*values[:3]))
        return _line(positions, collector)
    if kind == "Model":
        collector.skipped["3D models"] += 1
        return None
    return _combine([
        _kml_geometry(child, collector, depth + 1) for child in element if _tag(child) in _KML_GEOMETRIES
    ])


def _kml_properties(placemark, collector):
    properties = {}
    for name in ("name", "description", "address"):
        text = _text(_child(placemark, name))
        if text:
            properties[name] = collector.value(text)
    for container, fields in (("TimeStamp", ("when",)), ("TimeSpan", ("begin", "end"))):
        element = _child(placemark, container)
        for field in fields if element is not None else ():
            text = _text(_child(element, field))
            if text:
                properties[field] = collector.value(text)
    extended = _child(placemark, "ExtendedData")
    for item in extended if extended is not None else ():
        if _tag(item) == "Data" and item.get("name"):
            properties[item.get("name")] = collector.value(_text(_child(item, "value")))
        elif _tag(item) == "SchemaData":
            for field in _children(item, "SimpleData"):
                if field.get("name"):
                    properties[field.get("name")] = collector.value(_text(field))
    return properties


def _read_kml(handle, default_layer, collector):
    stack = []  # [tag, element, name]
    for event, element in iterparse(handle, events=("start", "end")):
        if event == "start":
            stack.append([_tag(element), element, ""])
            continue
        kind = stack.pop()[0]
        if not stack or stack[-1][0] not in _KML_CONTAINERS:
            continue
        if kind == "name":
            stack[-1][2] = _text(element)
        elif kind == "Placemark":
            folders = [name for tag, _, name in stack if tag == "Folder" and name]
            documents = [name for tag, _, name in stack if tag == "Document" and name]
            layer = " / ".join(folders) or (documents[-1] if documents else default_layer)
            geometry = _combine([
                _kml_geometry(child, collector) for child in element if _tag(child) in _KML_GEOMETRIES
            ])
            collector.add_feature(layer, geometry, _kml_properties(element, collector), element.get("id"))
        elif kind in _KML_SKIPPED:
            collector.skipped[_KML_SKIPPED[kind]] += 1
        # A handled element is dropped at once, so the whole document is never held.
        stack[-1][1].remove(element)
    _convert_to_wgs84((), _WGS84_CRS, collector)


def _gpx_position(element, collector):
    collector.add_vertices(1)
    height = _text(_child(element, "ele")) or None
    try:
        return _position(element.get("lon"), element.get("lat"), height)
    except (TypeError, ValueError) as exc:
        if isinstance(exc, GeospatialConversionError):
            raise
        raise GeospatialConversionError("The GPX has a point whose latitude, longitude or elevation can't be read.") from exc


def _gpx_properties(element, collector, fields=("name", "cmt", "desc", "type", "sym", "time")):
    found = ((field, _text(_child(element, field))) for field in fields)
    return {field: collector.value(text) for field, text in found if text}


def _read_gpx(handle, _default_layer, collector):
    stack = []
    route, segments, segment, times = [], [], [], []
    for event, element in iterparse(handle, events=("start", "end")):
        if event == "start":
            stack.append(element)
            continue
        stack.pop()
        if not stack:
            continue
        kind, parent = _tag(element), _tag(stack[-1])
        if kind == "wpt" and parent == "gpx":
            geometry = {"type": "Point", "coordinates": _gpx_position(element, collector)}
            collector.add_feature("Waypoints", geometry, _gpx_properties(element, collector))
        elif kind == "rtept" and parent == "rte":
            route.append(_gpx_position(element, collector))
        elif kind == "trkpt" and parent == "trkseg":
            segment.append(_gpx_position(element, collector))
            recorded = _text(_child(element, "time"))
            if recorded:
                times = [times[0] if times else recorded, recorded]
        elif kind == "trkseg" and parent == "trk":
            segments.append(_line(segment, collector))
            segment = []
        elif kind == "rte" and parent == "gpx":
            collector.add_feature("Routes", _line(route, collector), _gpx_properties(element, collector))
            route = []
        elif kind == "trk" and parent == "gpx":
            properties = _gpx_properties(element, collector)
            if times:
                properties["start_time"], properties["end_time"] = map(collector.value, times)
            lines = [line["coordinates"] for line in segments if line]
            geometry = {"type": "MultiLineString", "coordinates": lines} if lines else None
            collector.add_feature("Tracks", geometry, properties)
            segments, times = [], []
        elif parent not in {"gpx", "trkseg"}:
            continue
        stack[-1].remove(element)
    _convert_to_wgs84((), _WGS84_CRS, collector)


def _read_kml_file(path, stem, collector, _assigned_crs):
    with open(path, "rb") as handle:
        _read_kml(handle, stem, collector)


def _read_gpx_file(path, stem, collector, _assigned_crs):
    with open(path, "rb") as handle:
        _read_gpx(handle, stem, collector)


def _read_kmz(path, stem, collector, _assigned_crs):
    _check_zip_directory_size(path)
    with zipfile.ZipFile(path) as archive:
        documents = [
            entry for entry in _checked_entries(archive, MAX_KMZ_ENTRIES)
            if entry.filename.lower().endswith(".kml") and "/" not in entry.filename
        ]
        if not documents:
            raise GeospatialConversionError("This KMZ holds no KML document.")
        main = next((entry for entry in documents if entry.filename.lower() == "doc.kml"), documents[0])
        if len(documents) > 1:
            collector.skipped["other KML documents in the KMZ"] += len(documents) - 1
        with _ArchiveReader(archive, collector.max_bytes).open(main) as handle:
            if _xml_root(handle) != "kml":
                raise GeospatialConversionError(f"{main.filename[:80]!r} in the KMZ is not a KML document.")
            _read_kml(handle, stem, collector)


# ---------------------------------------------------------------------------
# Shapefile
# ---------------------------------------------------------------------------

def _encoding_from_cpg(text):
    """The Python codec a .cpg file names, or None when it names nothing usable."""
    name = re.sub(r"^(ANSI|OEM|CP|WINDOWS)[\s_-]*(?=\d)", "", text.strip(), flags=re.IGNORECASE)
    if name == "65001":
        return "utf-8"
    if re.fullmatch(r"8859[\s_-]?\d{1,2}", name):
        name = "iso8859-" + re.sub(r"^8859[\s_-]?", "", name)
    elif name.isdigit():
        name = f"cp{name}"
    else:
        name = re.sub(r"^ISO[\s_-]*8859[\s_-]*", "iso8859-", name, flags=re.IGNORECASE)
    try:
        "a".encode(name).decode(name)
    except (LookupError, ValueError):
        return None
    return name


def _table_encoding(table):
    """UTF-8 when the whole table reads as UTF-8, else Latin-1, which every byte can be."""
    table.seek(8)
    header_length = struct.unpack("<H", table.read(2))[0]
    table.seek(header_length)
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        while chunk := table.read(_COPY_BYTES):
            decoder.decode(chunk)
        decoder.decode(b"", final=True)
        return "utf-8"
    except UnicodeDecodeError:
        return "latin-1"
    finally:
        table.seek(0)


def _shape_geometry(shape, collector):
    if shape.shapeType == shapefile.NULL:
        return None
    if shape.shapeType == shapefile.MULTIPATCH:
        collector.skipped["3D multipatch shapes"] += 1
        return None
    points = shape.points
    collector.add_vertices(len(points))
    if not points:
        return None
    heights = getattr(shape, "z", None)
    if heights is None or len(heights) != len(points):
        heights = [None] * len(points)
    # The format writes "no height" as any value below -1e38.
    heights = [height if height is not None and height > -1e38 else None for height in heights]
    positions = [_position(point[0], point[1], height) for point, height in zip(points, heights)]
    if shape.shapeType in {shapefile.POINT, shapefile.POINTM, shapefile.POINTZ}:
        return {"type": "Point", "coordinates": positions[0]}
    if shape.shapeType in {shapefile.MULTIPOINT, shapefile.MULTIPOINTM, shapefile.MULTIPOINTZ}:
        return {"type": "MultiPoint", "coordinates": positions}
    starts = list(shape.parts)
    parts = [positions[start:end] for start, end in zip(starts, starts[1:] + [len(positions)])]
    if shape.shapeType in {shapefile.POLYLINE, shapefile.POLYLINEM, shapefile.POLYLINEZ}:
        return _combine([_line(part, collector) for part in parts])
    if len(parts) > MAX_POLYGON_RINGS:
        raise GeospatialConversionError(
            f"Feature {len(collector.features) + 1} has {len(parts):,} polygon rings; the most allowed is {MAX_POLYGON_RINGS:,}."
        )
    rings = [ring for ring in map(_ring, parts) if ring]
    collector.skipped["polygon rings with fewer than three corners"] += len(parts) - len(rings)
    if not rings:
        return None
    # A shapefile lists rings flat; the library works out which outer ring each hole belongs to.
    polygons = [[list(ring) for ring in polygon] for polygon in shapefile.organize_polygon_rings(rings)]
    if len(polygons) == 1:
        return {"type": "Polygon", "coordinates": polygons[0]}
    return {"type": "MultiPolygon", "coordinates": polygons}


def _shapefile_extent(reader, members):
    """The bounding box in the .shp header."""
    with reader.open(members[".shp"]) as shp:
        header = shp.read(68)
    return struct.unpack("<4d", header[36:68]) if len(header) == 68 else None


def _read_shapefile_layer(reader, members, layer, collector, assigned_crs):
    crs = None
    if ".prj" in members:
        crs = _crs_from_wkt(reader.text(members[".prj"]), f"{layer}.prj")
    crs = _declared_or_assigned(
        crs, assigned_crs, collector, layer, lambda: _shapefile_extent(reader, members),
        "Add the .prj file and upload again.",
    )
    if crs is None:
        return
    encoding = _encoding_from_cpg(reader.text(members[".cpg"])) if ".cpg" in members else None

    first = len(collector.features)
    with reader.open(members[".shp"]) as shp, reader.open(members[".shx"]) as shx, reader.open(members[".dbf"]) as dbf:
        source = shapefile.Reader(
            shp=shp, shx=shx, dbf=dbf, encoding=encoding or _table_encoding(dbf), encodingErrors="replace",
        )
        # Deleted rows are kept as None so that rows and shapes stay in step.
        rows = source.iterRecords(deleted_as_None=True)
        missing = object()
        for shape, row in zip_longest(source.iterShapes(), rows, fillvalue=missing):
            if shape is missing:
                raise GeospatialConversionError(f"{layer}.dbf has more rows than {layer}.shp has shapes.")
            if row is None:
                continue
            values = {} if row is missing else row.as_dict()
            geometry = _shape_geometry(shape, collector)
            collector.add_feature(layer, geometry, {name: collector.value(value) for name, value in values.items()})
    _convert_to_wgs84((feature["geometry"] for feature in collector.features[first:]), crs, collector)


def _read_shapefile_zip(path, _stem, collector, assigned_crs):
    _check_zip_directory_size(path)
    with zipfile.ZipFile(path) as archive:
        entries = _checked_entries(archive, MAX_SHAPEFILE_ZIP_ENTRIES)
        groups = {}
        for entry in entries:
            name = PurePosixPath(entry.filename)
            suffix = name.suffix.lower()
            if suffix in {".shp", ".shx", ".dbf", ".prj", ".cpg"}:
                groups.setdefault(str(name.with_suffix("")).casefold(), {})[suffix] = entry
        layers = [members for members in groups.values() if ".shp" in members]
        if not layers:
            if any(entry.filename.lower().endswith(".kml") for entry in entries):
                raise GeospatialConversionError("This zip holds a KML document. Rename it to .kmz and upload again.")
            raise GeospatialConversionError("This zip is not a shapefile bundle. Expected .shp, .shx and .dbf files.")
        reader = _ArchiveReader(archive, collector.max_bytes)
        for members in layers:
            layer = PurePosixPath(members[".shp"].filename).stem
            absent = [suffix for suffix in (".shx", ".dbf") if suffix not in members]
            if absent:
                raise GeospatialConversionError(f"{layer}.shp is missing {' and '.join(layer + suffix for suffix in absent)}.")
            _read_shapefile_layer(reader, members, layer, collector, assigned_crs)


# ---------------------------------------------------------------------------
# GeoPackage
# ---------------------------------------------------------------------------

_WKB_NAMES = {1: "Point", 2: "LineString", 3: "Polygon", 4: "MultiPoint", 5: "MultiLineString",
              6: "MultiPolygon", 7: "GeometryCollection"}


class _WkbReader:
    """Reads the OGC well-known binary geometry stored in a GeoPackage."""

    def __init__(self, data, offset, collector):
        self._data = data
        self._offset = offset
        self._collector = collector

    def _take(self, layout):
        values = struct.unpack_from(layout, self._data, self._offset)
        self._offset += struct.calcsize(layout)
        return values

    def _count(self, order, item_bytes):
        count = self._take(f"{order}I")[0]
        if count * item_bytes > len(self._data) - self._offset:
            raise GeospatialConversionError("The GeoPackage has a damaged geometry.")
        return count

    def _positions(self, order, count, size, has_height):
        self._collector.add_vertices(count)
        values = self._take(f"{order}{count * size}d")
        return [
            _position(values[index], values[index + 1], values[index + 2] if has_height else None)
            for index in range(0, len(values), size)
        ]

    def geometry(self, depth=0):
        if depth > MAX_GEOMETRY_DEPTH:
            raise GeospatialConversionError("The GeoPackage nests geometry too deeply to read.")
        order = "<" if self._take("B")[0] == 1 else ">"
        code = self._take(f"{order}I")[0]
        kind, dimensions = _WKB_NAMES.get(code % 1000), code // 1000
        if kind is None or dimensions > 3:
            raise _UnsupportedGeometry()
        size = {0: 2, 1: 3, 2: 3, 3: 4}[dimensions]
        has_height = dimensions in {1, 3}
        if kind == "Point":
            values = self._take(f"{order}{size}d")
            if math.isnan(values[0]) and math.isnan(values[1]):
                return None  # the encoding of an empty point
            self._collector.add_vertices(1)
            return {"type": "Point", "coordinates": _position(values[0], values[1], values[2] if has_height else None)}
        if kind == "LineString":
            count = self._count(order, 8 * size)
            return _line(self._positions(order, count, size, has_height), self._collector) if count else None
        if kind == "Polygon":
            rings = [
                self._positions(order, self._count(order, 8 * size), size, has_height)
                for _ in range(self._count(order, 4))
            ]
            return _polygon(rings, self._collector) if rings else None
        members = [self.geometry(depth + 1) for _ in range(self._count(order, 5))]
        members = [member for member in members if member]
        if kind == "GeometryCollection":
            return {"type": kind, "geometries": members} if members else None
        if any(member["type"] != kind.removeprefix("Multi") for member in members):
            raise GeospatialConversionError("The GeoPackage has a damaged geometry.")
        return {"type": kind, "coordinates": [member["coordinates"] for member in members]} if members else None


class _UnsupportedGeometry(Exception):
    """A geometry type GeoJSON has no equivalent for, such as a curve."""


def _geopackage_geometry(blob, collector):
    if blob is None:
        return None
    if not isinstance(blob, bytes) or len(blob) < 8 or blob[:2] != b"GP":
        raise GeospatialConversionError("The GeoPackage has a damaged geometry.")
    flags = blob[3]
    envelope = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}.get((flags >> 1) & 0x07)
    if envelope is None:
        raise GeospatialConversionError("The GeoPackage has a damaged geometry.")
    if flags & 0x20:
        collector.skipped["geometries of an extended type"] += 1
        return None
    try:
        return _WkbReader(blob, 8 + envelope, collector).geometry()
    except _UnsupportedGeometry:
        collector.skipped["curves and surfaces"] += 1
        return None
    except struct.error as exc:
        raise GeospatialConversionError("The GeoPackage has a damaged geometry.") from exc


def _quoted(name):
    return '"' + str(name).replace('"', '""') + '"'


def _open_geopackage(path, collector):
    connection = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro&immutable=1", uri=True)
    try:
        connection.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
        connection.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_VIEW, False)
        connection.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False)
        connection.setconfig(sqlite3.SQLITE_DBCONFIG_TRUSTED_SCHEMA, False)
        connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, min(collector.max_bytes, 1_000_000_000))
        connection.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
        connection.execute("PRAGMA query_only = ON")
        connection.execute("PRAGMA cell_size_check = ON")
        connection.text_factory = lambda value: value.decode("utf-8", errors="replace")
        deadline = time.monotonic() + GEOPACKAGE_TIME_LIMIT_SECONDS
        connection.set_progress_handler(lambda: time.monotonic() > deadline, 10_000)
    except BaseException:
        connection.close()
        raise
    return connection


def _require_table(connection, name):
    """Refuse a name that is not an ordinary table: a view or virtual table runs the file's own SQL."""
    row = connection.execute(
        "SELECT type, sql FROM sqlite_master WHERE name = ? COLLATE NOCASE AND type IN ('table', 'view')", (name,),
    ).fetchone()
    if row is None:
        raise GeospatialConversionError(f"The GeoPackage has no table named {str(name)[:80]!r}.")
    if row[0] != "table" or re.match(r"\s*CREATE\s+VIRTUAL", row[1] or "", re.IGNORECASE):
        raise GeospatialConversionError(f"{str(name)[:80]!r} in the GeoPackage is not an ordinary table, so it can't be read.")


def _geopackage_crs(connection, srs_id, layer):
    if srs_id in (0, -1, None):
        return None
    row = connection.execute(
        "SELECT organization, organization_coordsys_id, definition FROM gpkg_spatial_ref_sys WHERE srs_id = ?", (srs_id,),
    ).fetchone()
    if row is None:
        return None
    if str(row[0]).upper() == "EPSG":
        return _crs_from_epsg(row[1], f"Layer {layer!r}")
    if not row[2] or str(row[2]).strip().lower() == "undefined":
        return None
    return _crs_from_wkt(str(row[2]), f"layer {layer!r}")


def _geopackage_extent(connection, table):
    """The layer's own bounding box. A file may leave it empty or leave the columns out."""
    try:
        return connection.execute(
            "SELECT min_x, min_y, max_x, max_y FROM gpkg_contents WHERE table_name = ? COLLATE NOCASE", (table,),
        ).fetchone()
    except sqlite3.OperationalError:
        return None


def _read_geopackage(path, _stem, collector, assigned_crs):
    connection = _open_geopackage(path, collector)
    try:
        for table in ("gpkg_contents", "gpkg_spatial_ref_sys"):
            _require_table(connection, table)
        contents = connection.execute("SELECT table_name, data_type FROM gpkg_contents ORDER BY rowid").fetchmany(1001)
        if len(contents) > 1000:
            raise GeospatialConversionError("The GeoPackage lists more than 1,000 layers.")
        for table, data_type in contents:
            if data_type == "features":
                _read_geopackage_layer(connection, table, collector, assigned_crs)
            else:
                collector.skipped["image tile layers" if data_type == "tiles" else f"{str(data_type)[:40]} tables"] += 1
    except sqlite3.OperationalError as exc:
        if "interrupted" in str(exc):
            raise GeospatialConversionError("The GeoPackage took too long to read.") from exc
        raise
    finally:
        connection.close()


def _read_geopackage_layer(connection, table, collector, assigned_crs):
    _require_table(connection, table)
    _require_table(connection, "gpkg_geometry_columns")
    row = connection.execute(
        "SELECT column_name, srs_id FROM gpkg_geometry_columns WHERE table_name = ? COLLATE NOCASE", (table,),
    ).fetchone()
    if row is None:
        raise GeospatialConversionError(f"The GeoPackage doesn't say which column of {table!r} holds its shapes.")
    geometry_column, srs_id = row
    crs = _declared_or_assigned(
        _geopackage_crs(connection, srs_id, table), assigned_crs, collector, table,
        lambda: _geopackage_extent(connection, table),
        f"Set one for layer {table!r} in the software that made the file and upload again.",
    )
    if crs is None:
        return
    columns = connection.execute(f"PRAGMA table_info({_quoted(table)})").fetchall()
    names = [column[1] for column in columns]
    if str(geometry_column).casefold() not in {name.casefold() for name in names}:
        raise GeospatialConversionError(f"Layer {table!r} has no column named {str(geometry_column)[:80]!r}.")
    keys = [column[1] for column in columns if column[5]]
    key = keys[0] if len(keys) == 1 else None

    first = len(collector.features)
    for values in connection.execute(f"SELECT {', '.join(map(_quoted, names))} FROM {_quoted(table)}"):
        geometry, feature_id, properties = None, None, {}
        for name, value in zip(names, values):
            if name.casefold() == str(geometry_column).casefold():
                geometry = _geopackage_geometry(value, collector)
            elif name == key and isinstance(value, int):
                feature_id = value
            else:
                properties[name] = collector.value(value)
        collector.add_feature(table, geometry, properties, feature_id)
    _convert_to_wgs84((feature["geometry"] for feature in collector.features[first:]), crs, collector)


# ---------------------------------------------------------------------------
# GeoJSON that names a coordinate system
# ---------------------------------------------------------------------------

_CRS_NAME_EPSG = re.compile(r"(?:urn:ogc:def:crs:EPSG:[^:]*:|EPSG:|https?://www\.opengis\.net/def/crs/EPSG/[^/]+/)(\d{1,7})", re.IGNORECASE)
_CRS_NAME_CRS84 = re.compile(r"(?:urn:ogc:def:crs:OGC:[^:]*:|OGC:|https?://www\.opengis\.net/def/crs/OGC/[^/]+/)CRS84h?", re.IGNORECASE)


def _geojson_crs(member):
    """The system a GeoJSON ``crs`` member names, from the 2008 form of the format."""
    name = member.get("properties", {}).get("name") if (
        isinstance(member, dict) and member.get("type") == "name" and isinstance(member.get("properties"), dict)
    ) else None
    if not isinstance(name, str):
        return None
    if _CRS_NAME_CRS84.fullmatch(name.strip()):
        return _WGS84_CRS
    match = _CRS_NAME_EPSG.fullmatch(name.strip())
    if match is None:
        raise GeospatialConversionError(f"The file names a coordinate system that isn't recognised: {name[:80]!r}.")
    return _crs_from_epsg(match.group(1), "The file")


def _geometry_extent(geometries):
    xs, ys = [math.inf, -math.inf], [math.inf, -math.inf]
    for geometry in geometries:
        for position in _positions(geometry):
            xs = [min(xs[0], position[0]), max(xs[1], position[0])]
            ys = [min(ys[0], position[1]), max(ys[1], position[1])]
    return xs[0], ys[0], xs[1], ys[1]


def _convert_geojson(path, collector, assigned_crs):
    data = parse_geojson_file(path)
    member = data.get("crs") if isinstance(data, dict) else None
    if member is None:
        # RFC 7946: a file with no crs member is WGS 84.
        collector.source_systems[crs_label(_WGS84_CRS)] = True
        return data
    features = data.get("features") if data.get("type") == "FeatureCollection" else [data]
    features = [feature for feature in features if isinstance(feature, dict)] if isinstance(features, list) else []
    geometries = [feature.get("geometry") if feature.get("type") == "Feature" else feature for feature in features]
    crs = _declared_or_assigned(
        _geojson_crs(member), assigned_crs, collector, "", lambda: _geometry_extent(geometries),
        "The file's crs member doesn't name one. Save the file in WGS 84 and upload again.",
    )
    if crs is None:
        return data
    _convert_to_wgs84(geometries, crs, collector)
    if collector.reprojected:
        # These describe the coordinates as they were.
        for item in (data, *features):
            item.pop("crs", None)
            item.pop("bbox", None)
    return data


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

_READERS = {
    "kml": _read_kml_file,
    "kmz": _read_kmz,
    "gpx": _read_gpx_file,
    "gpkg": _read_geopackage,
    "zip": _read_shapefile_zip,
}
# What each extension's content must be, and what to call other content that turns up.
_EXPECTED_CONTENT = {"kml": "kml", "kmz": "zip", "gpx": "gpx", "gpkg": "gpkg", "zip": "zip"}
_CONTENT_NAMES = {
    "kml": "a KML document", "gpx": "a GPX document", "zip": "a zip archive", "gpkg": "a GeoPackage",
    "sqlite": "a SQLite database that is not a GeoPackage", "xml": "another kind of XML",
}


def _detect_content(path):
    with open(path, "rb") as handle:
        head = handle.read(100)
        if head[:4] in {b"PK\x03\x04", b"PK\x05\x06"}:
            return "zip"
        if head[:16] == b"SQLite format 3\x00":
            return "gpkg" if head[68:72] in _GEOPACKAGE_APPLICATION_IDS else "sqlite"
        root = _xml_root(handle)
    if root is None:
        return None
    return root if root in {"kml", "gpx"} else "xml"


def _layer_summaries(features):
    layers = OrderedDict()
    for feature in features:
        layer = layers.setdefault(feature["layer"], {"name": feature["layer"], "feature_count": 0, "geometry_types": set()})
        layer["feature_count"] += 1
        if feature["geometry"]:
            layer["geometry_types"].add(feature["geometry"]["type"])
    return [{**layer, "geometry_types": sorted(layer["geometry_types"])} for layer in layers.values()]


def _read(path, extension, stem, collector, assigned_crs):
    if extension == "geojson":
        data = _convert_geojson(path, collector, assigned_crs)
        _refuse_undeclared(collector)
        return data, []
    found = _detect_content(path)
    if found != _EXPECTED_CONTENT[extension]:
        held = _CONTENT_NAMES.get(found, "something else")
        raise GeospatialConversionError(f"The file is named .{extension} but holds {held}.")
    _READERS[extension](path, stem, collector, assigned_crs)
    _refuse_undeclared(collector)
    if not any(feature["geometry"] for feature in collector.features):
        left_out = _skipped_items(collector)
        raise GeospatialConversionError(
            "The file has no points, lines or polygons to index." + (f" Left out: {'; '.join(left_out)}." if left_out else "")
        )
    return {"type": "FeatureCollection", "features": collector.features}, _layer_summaries(collector.features)


def _chosen_crs_failed(error):
    """The person's choice doesn't fit the file, so they are asked again rather than told it failed."""
    return CoordinateSystemNeededError(
        f"{NO_CRS_MESSAGE} The chosen one doesn't fit the file.",
        note=f"The chosen coordinate system doesn't fit the file. {error}"[:400],
    )


def _skipped_items(collector):
    return [f"{label} ({count:,})" for label, count in collector.skipped.items() if count]


def convert_vector_file(path, file_name, *, max_unpacked_bytes=DEFAULT_MAX_UNPACKED_BYTES, assigned_crs=None):
    """Read an uploaded map file and return ``ConvertedVector(data, details)``.

    ``max_unpacked_bytes`` bounds what an archive may hold once unzipped. ``assigned_crs`` is an
    EPSG code used only where the file declares no coordinate system. Raises
    ``GeospatialConversionError`` or ``GeoJsonValidationError``, both safe to show to the person,
    and ``CoordinateSystemNeededError`` when a person has to name the system, or name another one.
    """
    extension = Path(file_name).suffix.lstrip(".").lower()
    if extension not in SOURCE_LABELS:
        raise GeospatialConversionError(f".{extension} is not a supported map format.")
    collector = _Collector(max_unpacked_bytes)
    try:
        data, layers = _read(path, extension, Path(file_name).stem, collector, assigned_crs)
    except _UnplaceableError as exc:
        if collector.used_assigned_crs:
            raise _chosen_crs_failed(exc) from exc
        raise
    except (PublicValueError, OSError, UnicodeDecodeError):
        raise
    except Exception as exc:  # the parsers raise many types on damaged or hostile input
        log_event(
            "[GEOSPATIAL_INGESTION] A map file could not be read.",
            extra={"source_format": extension, "error_type": type(exc).__name__, "error": str(exc)[:500]},
            level=logging.WARNING,
        )
        raise GeospatialConversionError(f"The {SOURCE_LABELS[extension]} file is damaged or can't be read.") from exc

    source_systems = ", ".join(collector.source_systems)
    try:
        validate_geojson(data)
    except RecursionError as exc:
        raise GeoJsonValidationError("The file is nested too deeply to read.") from exc
    except GeoJsonValidationError as exc:
        if collector.used_assigned_crs:
            raise _chosen_crs_failed(exc) from exc
        if extension == "geojson" and not collector.reprojected:
            raise
        raise GeospatialConversionError(
            f"The file's coordinates don't fit its stated coordinate system, {source_systems}, "
            f"which is probably wrong. {exc}"
        ) from exc

    accuracies = list(collector.operations.values())
    return ConvertedVector(data, {
        "source_format": SOURCE_LABELS[extension],
        "source_crs": source_systems,
        "reprojected": collector.reprojected,
        "transformation": "; ".join(collector.operations) or None,
        "accuracy_m": max(accuracies) if accuracies and None not in accuracies else None,
        "layers": layers,
        "skipped": _skipped_items(collector),
        "assigned_crs_used": collector.used_assigned_crs,
    })


def conversion_document_metadata(details):
    """The document-record fields that say where a map file's coordinates came from."""
    return {
        "geo_source_format": details["source_format"],
        "geo_source_crs": details["source_crs"],
        "geo_reprojected": details["reprojected"],
        "geo_transformation": details["transformation"],
        "geo_transformation_accuracy_m": details["accuracy_m"],
        "geo_layers": details["layers"][:MAX_LISTED_LAYERS],
        "geo_layer_count": len(details["layers"]),
    }


def conversion_summary_lines(details):
    """Lines for the index summary, so a chat can say what the file was and how it was converted."""
    lines = []
    if details["reprojected"]:
        accuracy = details["accuracy_m"]
        stated = f"stated accuracy {accuracy:g} m" if accuracy is not None else "accuracy not stated"
        lines.append(f"Source coordinate system: {details['source_crs']}")
        lines.append(f"Converted to WGS 84 with: {details['transformation']} ({stated})")
    if details["layers"]:
        shown = [f"{layer['name']} ({layer['feature_count']} features)" for layer in details["layers"][:MAX_LISTED_LAYERS]]
        more = len(details["layers"]) - len(shown)
        lines.append(f"Layers: {', '.join(shown)}" + (f" and {more} more" if more else ""))
    if details["skipped"]:
        lines.append(f"Left out of the index: {'; '.join(details['skipped'])}")
    return lines
