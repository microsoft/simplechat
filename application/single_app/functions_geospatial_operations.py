# functions_geospatial_operations.py
"""Spatial arithmetic on WGS 84 geometries: measure, buffer, relate and convert.

Nothing here reads storage or calls a server. A geometry comes in as GeoJSON with
``[longitude, latitude]`` positions, and every number that leaves names its unit and its method.

Two methods are used, and a result always says which:

* **Geodesic**, on the WGS 84 ellipsoid (pyproj ``Geod``): distances, lengths, perimeters and areas.
  The edge between two positions is the shortest path over the ellipsoid.
* **Planar in a local projection**: buffers, overlaps and the tests such as "contains", which need a
  plane. The plane is an azimuthal equidistant projection centred on the geometries themselves, never
  degrees. Its largest scale error over the geometries is computed and returned, and geometries too wide
  for it are refused. The area and length of an overlap are then measured geodesically.

A geometry that is not valid is reported and not used. It is repaired only when that is asked for, and
the result says what the repair changed.
"""

import json
import math
import re
from collections import namedtuple

import numpy as np
import shapely
from pyproj import CRS, Geod, Transformer
from pyproj.exceptions import ProjError
from pyproj.network import set_network_enabled
from shapely.errors import ShapelyError
from shapely.geometry import GeometryCollection, LineString, MultiPolygon, Point, Polygon, box, mapping, shape
from shapely.ops import nearest_points
from shapely.validation import explain_validity

from functions_geojson import GeoJsonValidationError, validate_geojson
from geospatial_settings import DEFAULT_MAX_VERTICES
from public_errors import PublicValueError


# PROJ must never download a grid file: this module makes no outbound call.
set_network_enabled(active=False)

MAX_INPUT_CHARACTERS = 512 * 1024
MAX_BUFFER_METERS = 1_000_000
MAX_LOCAL_RADIUS_METERS = 1_000_000
MAX_RESULT_VERTICES = 20_000
# A larger shape is described and not returned: its coordinates would fill the conversation.
MAX_RETURNED_VERTICES = 2_000
MAX_DENSIFIED_VERTICES = 200_000
# A stored feature can be larger than one passed to a call.
MAX_FEATURE_EDGE_VERTICES = 5_000_000
MAX_CONVERTED_POSITIONS = 1_000
# The features one saved GeoJSON file may hold.
MAX_FILE_FEATURES = 2_000
# A long edge is divided along its geodesic before it is drawn on the plane, so it stays that path.
DENSIFY_METERS = 25_000
# A quarter circle in 32 parts: a buffer's radius is short by at most 0.03% between its vertices.
BUFFER_QUARTER_SEGMENTS = 32
# Positions on the plane are compared to this, so two shapes that share an edge are found to touch.
PRECISION_METERS = 0.01
RESULT_DECIMALS = 7  # about one centimetre

GEOD = Geod(ellps="WGS84")
GEODESIC = "geodesic, WGS 84 ellipsoid"
WGS84 = CRS.from_epsg(4326)
MEAN_RADIUS_METERS = 6_371_008.8

_LENGTH_UNITS = (("km", 1_000.0), ("mi", 1_609.344), ("nmi", 1_852.0), ("ft", 0.3048))
_AREA_UNITS = (("ha", 10_000.0), ("km2", 1_000_000.0), ("acres", 4_046.8564224), ("mi2", 2_589_988.110336))

_CRS_CODE = re.compile(r"(?:(EPSG|ESRI)\s*:\s*)?(\d{4,6})", re.IGNORECASE)
_CRS84 = re.compile(r"(?:OGC\s*:\s*)?CRS84|WGS\s*-?84", re.IGNORECASE)

# An edge shorter than this in degrees is shorter than DENSIFY_METERS anywhere, so it is never divided.
SHORT_EDGE_DEGREES = 0.15
# Past a quarter of the way round the Earth the plane is stretched too far to test a shape on.
MAX_PLANE_REACH_METERS = 10_000_000
# A distance from the centre stays right almost to the other side of the Earth, 20,000 km away.
MAX_RANKED_METERS = 19_900_000

ParsedGeometry = namedtuple("ParsedGeometry", "shape notes")
FeatureMeasures = namedtuple("FeatureMeasures", "type vertices bounds area length valid")


class GeospatialInputError(PublicValueError):
    """A geometry or argument that cannot be used, stated for the person and the agent."""

    def __init__(self, message, *, error_type="validation", details=None):
        super().__init__(message)
        self.error_type = error_type
        self.details = details or {}


# ---------------------------------------------------------------------------
# Numbers that say what they are
# ---------------------------------------------------------------------------

def quantity(value, unit, method):
    return {"value": value, "unit": unit, "method": method}


def _rounded(value):
    """Three decimals, or six significant digits for a value too small for them."""
    return round(value, 3) if abs(value) >= 1 else float(f"{value:.6g}")


def _with_conversions(value, unit, method, units):
    result = quantity(_rounded(value), unit, method)
    # Given here so that nobody has to convert the number themselves.
    result["also"] = {name: float(f"{value / size:.8g}") for name, size in units}
    return result


def length_quantity(meters, method=GEODESIC):
    return _with_conversions(meters, "m", method, _LENGTH_UNITS)


def area_quantity(square_meters, method=GEODESIC):
    return _with_conversions(square_meters, "m2", method, _AREA_UNITS)


# ---------------------------------------------------------------------------
# Reading a geometry
# ---------------------------------------------------------------------------

def _load_json(value, name):
    if isinstance(value, str):
        if len(value) > MAX_INPUT_CHARACTERS:
            raise GeospatialInputError(
                f"{name} is longer than {MAX_INPUT_CHARACTERS // 1024} KB of text.", error_type="too_large",
            )
        try:
            return json.loads(value)
        except (ValueError, RecursionError) as exc:
            raise GeospatialInputError(f"{name} must be JSON: a GeoJSON geometry.") from exc
    return value


def _closed(rings):
    """The rings with each one closed, and how many had to be."""
    closed, count = [], 0
    for ring in rings:
        if isinstance(ring, list) and len(ring) >= 3 and ring[0] != ring[-1]:
            ring, count = [*ring, ring[0]], count + 1
        closed.append(ring)
    return closed, count


def _close_open_rings(geometry):
    coordinates = geometry.get("coordinates")
    if not isinstance(coordinates, list):
        return geometry, 0
    if geometry.get("type") == "Polygon":
        coordinates, count = _closed(coordinates)
    elif geometry.get("type") == "MultiPolygon" and all(isinstance(rings, list) for rings in coordinates):
        parts = [_closed(rings) for rings in coordinates]
        coordinates, count = [rings for rings, _count in parts], sum(count for _rings, count in parts)
    else:
        return geometry, 0
    return {**geometry, "coordinates": coordinates}, count


def _unwrapped(positions):
    """Longitudes that never jump by more than half a turn, so a crossing of the 180th meridian is continuous."""
    result, previous = [], None
    for longitude, latitude in positions:
        if previous is not None:
            longitude += 360 * round((previous - longitude) / 360)
        result.append((longitude, latitude))
        previous = longitude
    return result


def _vertex_count(geometry):
    return int(shapely.get_num_coordinates(geometry))


def _polygons(geometry):
    return [part for part in _parts(geometry) if part.geom_type == "Polygon"]


def _parts(geometry):
    return list(geometry.geoms) if hasattr(geometry, "geoms") else [geometry]


def _flattened(geometry):
    """Every point, line and polygon in a geometry, however deeply it is nested."""
    parts = _parts(geometry)
    return parts if parts == [geometry] else [item for part in parts for item in _flattened(part)]


def _rings(polygon):
    return [polygon.exterior, *polygon.interiors]


def _shift(positions, reference):
    """Move a hole by whole turns so that it lies over its unwrapped shell."""
    turns = 360 * round((reference - positions[0][0]) / 360)
    return [(longitude + turns, latitude) for longitude, latitude in positions]


def _unwrapped_polygon(polygon):
    """The polygon with continuous longitudes, or None when a ring goes round a pole."""
    rings = [_unwrapped(ring.coords) for ring in _rings(polygon)]
    if any(abs(ring[0][0] - ring[-1][0]) > 1 for ring in rings):
        return None
    middle = (min(x for x, _y in rings[0]) + max(x for x, _y in rings[0])) / 2
    return Polygon(rings[0], [_shift(ring, middle) for ring in rings[1:]])


def _seen_from_pole(polygon):
    """The polygon on a plane centred on the pole its ring goes round. Good enough to find crossing edges."""
    pole = 90 if sum(latitude for _longitude, latitude in polygon.exterior.coords) > 0 else -90

    def view(ring):
        return [
            (abs(pole - latitude) * math.cos(math.radians(longitude)), abs(pole - latitude) * math.sin(math.radians(longitude)))
            for longitude, latitude in ring.coords
        ]

    return Polygon(view(polygon.exterior), [view(ring) for ring in polygon.interiors])


def _on_seam(geometry):
    """Whether a position lies on the 180th meridian or a pole, where a flat map cuts a shape in two."""
    coordinates = shapely.get_coordinates(geometry)
    return bool(((abs(abs(coordinates[:, 0]) - 180) < 1e-9) | (abs(abs(coordinates[:, 1]) - 90) < 1e-9)).any())


def _validity_problem(geometry):
    """Why the geometry is not valid, or None."""
    if geometry.is_valid:
        return None
    polygons = _polygons(geometry)
    if polygons and len(polygons) == len(_parts(geometry)):
        flat = [_unwrapped_polygon(polygon) for polygon in polygons]
        if any(polygon is None for polygon in flat):
            # A ring round a pole has no flat form in degrees, so it is looked at from above the pole.
            if len(polygons) == 1 and _seen_from_pole(polygons[0]).is_valid:
                return None
        elif all(polygon.is_valid for polygon in flat) and (len(flat) == 1 or MultiPolygon(flat).is_valid):
            return None
    return explain_validity(geometry)


def _repaired(geometry, name):
    fixed = shapely.make_valid(geometry, method="structure", keep_collapsed=False)
    if fixed.is_empty or not fixed.is_valid:
        raise GeospatialInputError(f"{name} can't be repaired into a shape with an area.", error_type="invalid_geometry")
    return fixed


def parse_geometry(value, name, *, max_vertices=DEFAULT_MAX_VERTICES, repair=False):
    """Read one GeoJSON geometry or Feature. Returns the shape and what a person should know about it."""
    data = _load_json(value, name)
    if isinstance(data, list) and len(data) in (2, 3) and not any(isinstance(item, (list, dict)) for item in data):
        data = {"type": "Point", "coordinates": data}
    if isinstance(data, dict) and data.get("type") == "Feature":
        data = data.get("geometry")
    if not isinstance(data, dict):
        raise GeospatialInputError(f"{name} must be a GeoJSON geometry with [longitude, latitude] positions.")
    if data.get("type") in ("FeatureCollection", "GeometryCollection"):
        raise GeospatialInputError(f"{name} must be one geometry, not a {data['type']}. Send each geometry on its own.")

    notes = []
    if repair:
        data, closed = _close_open_rings(data)
        if closed:
            notes.append(f"Repaired {name}: {closed} open ring{'s were' if closed > 1 else ' was'} closed.")
    try:
        validate_geojson(data)
        geometry = shape(data)
    except GeoJsonValidationError as exc:
        raise GeospatialInputError(f"{name} is not usable: {exc.public_message}", error_type="invalid_geometry") from exc
    except (ShapelyError, ValueError, TypeError, OverflowError, RecursionError) as exc:
        raise GeospatialInputError(f"{name} is not a readable GeoJSON geometry.", error_type="invalid_geometry") from exc
    if geometry.is_empty:
        raise GeospatialInputError(f"{name} has no positions.", error_type="invalid_geometry")
    count = _vertex_count(geometry)
    if count > max_vertices:
        raise GeospatialInputError(
            f"{name} has {count:,} vertices. The limit is {max_vertices:,}.", error_type="too_large",
        )
    if geometry.has_z:
        geometry = shapely.force_2d(geometry)
        notes.append(f"Heights in {name} are not used.")

    problem = _validity_problem(geometry)
    if problem and not repair:
        raise GeospatialInputError(
            f"{name} is not a valid shape: {problem}. Nothing was computed. "
            "Correct it, or call again with repair set to true.",
            error_type="invalid_geometry",
        )
    if problem:
        fixed = _repaired(geometry, name)
        notes.append(
            f"Repaired {name}: {problem}. It was a {geometry.geom_type} with {count} vertices in "
            f"{len(_parts(geometry))} part(s) and is now a {fixed.geom_type} with "
            f"{_vertex_count(fixed)} vertices in {len(_parts(fixed))} part(s)."
        )
        geometry = fixed
    return ParsedGeometry(geometry, notes)


_WGS84_NAMES = ("CRS84", "4326")


def feature_collection(value, name):
    """One GeoJSON FeatureCollection from a collection, a list of Features, a Feature or a geometry.

    Every feature keeps its id, geometry and properties; other members are dropped. Nothing is repaired:
    a file states what it was given, or is not made.
    """
    data = _load_json(value, name)
    crs = data.get("crs") if isinstance(data, dict) else None
    if crs is not None and not any(known in json.dumps(crs) for known in _WGS84_NAMES):
        raise GeospatialInputError(
            f"{name} names a coordinate system other than WGS 84. Convert its positions to longitude and latitude first.",
        )
    if isinstance(data, dict) and data.get("type") == "FeatureCollection":
        features = data.get("features")
    elif isinstance(data, dict):
        features = [data]
    else:
        features = data
    if not isinstance(features, list) or not features:
        raise GeospatialInputError(f"{name} must be a GeoJSON FeatureCollection or a list of at least one Feature.")
    if len(features) > MAX_FILE_FEATURES:
        raise GeospatialInputError(
            f"{name} has {len(features):,} features. A file can hold {MAX_FILE_FEATURES:,}.", error_type="too_large",
        )
    kept = []
    for index, feature in enumerate(features):
        if isinstance(feature, dict) and feature.get("type") != "Feature" and (
            "coordinates" in feature or "geometries" in feature
        ):
            feature = {"type": "Feature", "geometry": feature}
        if not isinstance(feature, dict) or not feature.get("geometry"):
            raise GeospatialInputError(f"{name}: feature {index + 1} has no geometry.", error_type="invalid_geometry")
        kept.append({
            "type": feature.get("type"),
            **({"id": feature["id"]} if feature.get("id") is not None else {}),
            "geometry": feature["geometry"], "properties": feature.get("properties") or {},
        })
    collection = {"type": "FeatureCollection", "features": kept}
    try:
        validate_geojson(collection)
    except (GeoJsonValidationError, RecursionError) as exc:
        reason = getattr(exc, "public_message", "it is nested too deeply")
        raise GeospatialInputError(f"{name} is not usable: {reason}", error_type="invalid_geometry") from exc
    return collection


# ---------------------------------------------------------------------------
# Geodesic measurement
# ---------------------------------------------------------------------------

def _line_length(positions):
    return GEOD.line_length([x for x, _y in positions], [y for _x, y in positions]) if len(positions) > 1 else 0.0


def _ring_measure(positions):
    """A ring's area and length. The sign only says which way the ring was drawn, so it is dropped."""
    area, length = GEOD.polygon_area_perimeter([x for x, _y in positions], [y for _x, y in positions])
    return abs(area), length


def _geodesic_area(geometry):
    total = 0.0
    for polygon in _polygons(geometry):
        shell, *holes = [_ring_measure(ring.coords)[0] for ring in _rings(polygon)]
        total += shell - sum(holes)
    return max(total, 0.0)


def _extent(parts):
    """``[west, south, east, north]`` of where the edges run, which can pass outside the vertices.

    A shape that crosses the 180th meridian gets the whole width of the map: this only has to be wide enough.
    """
    boxes = []
    for part in parts:
        positions = shapely.get_coordinates(part.exterior if part.geom_type == "Polygon" else part)
        steps = np.abs(np.diff(positions, axis=0)) if len(positions) > 1 else np.zeros((1, 2))
        south, north = positions[:, 1].min(), positions[:, 1].max()
        west, east = positions[:, 0].min(), positions[:, 0].max()
        if steps[:, 0].max() > 180:
            west, east = -180.0, 180.0
            flat = _unwrapped([tuple(position) for position in positions])
            if part.geom_type == "Polygon" and abs(flat[0][0] - flat[-1][0]) > 1:
                south, north = (south, 90.0) if positions[:, 1].sum() > 0 else (-90.0, north)
        if steps.max() > SHORT_EDGE_DEGREES:
            dense = np.array(_densified([tuple(position) for position in positions], MAX_FEATURE_EDGE_VERTICES))
            south, north = min(south, dense[:, 1].min()), max(north, dense[:, 1].max())
        boxes.append((west, south, east, north))
    boxes = np.array(boxes)
    return [float(boxes[:, 0].min()), float(boxes[:, 1].min()), float(boxes[:, 2].max()), float(boxes[:, 3].max())]


def feature_measures(geometry):
    """What is kept about one stored geometry. A shape that is not valid has no area or length."""
    if not geometry:
        return FeatureMeasures("none", 0, None, None, None, True)
    kind = geometry.get("type", "none")
    try:
        flat = shapely.force_2d(shape(geometry))
    except (ShapelyError, ValueError, TypeError):
        return FeatureMeasures(kind, 0, None, None, None, False)
    if flat.is_empty:
        return FeatureMeasures(kind, 0, None, None, None, True)
    parts = _flattened(flat)
    valid = _validity_problem(flat) is None
    area = sum(_geodesic_area(part) for part in parts) if valid else None
    length = sum(_geodesic_length(part) for part in parts) if valid else None
    return FeatureMeasures(kind, _vertex_count(flat), _extent(parts), area, length, valid)


def _geodesic_length(geometry):
    return sum(_line_length(part.coords) for part in _parts(geometry) if part.geom_type in ("LineString", "LinearRing"))


def _bounding_box(geometry):
    """``[west, south, east, north]`` of the vertices. West is greater than east across the 180th meridian."""
    west, south, east, north = geometry.bounds
    spans, crosses, pole = [], False, None
    for part in _parts(geometry):
        coordinates = part.exterior.coords if part.geom_type == "Polygon" else part.coords
        flat = _unwrapped(coordinates)
        if part.geom_type == "Polygon" and abs(flat[0][0] - flat[-1][0]) > 1:
            pole = 90.0 if sum(y for _x, y in flat) > 0 else -90.0
        low, high = min(x for x, _y in flat), max(x for x, _y in flat)
        crosses = crosses or low < -180 or high > 180
        spans.append((low, high))
    if pole is not None:
        return [-180.0, min(south, pole), 180.0, max(north, pole)]
    if crosses or (west == -180 and east == 180 and len(spans) > 1):
        ordered = sorted(((low + 180) % 360, high - low) for low, high in spans)
        reach, gap, start = ordered[-1][0] + ordered[-1][1] - 360, -1.0, 0.0
        for low, width in ordered:
            if low - reach > gap:
                gap, start = low - reach, low
            reach = max(reach, low + width)
        if gap > 0:
            west, east = start - 180, (start - gap) % 360 - 180
            west, east = (-180.0 if west == 180 else west), (180.0 if east == -180 else east)
    return [round(value, RESULT_DECIMALS) for value in (west, south, east, north)]


def measure_distance(start, end=None):
    """The geodesic distance between two points, or along a line when only a line is given."""
    if end is None:
        if start.geom_type not in ("LineString", "MultiLineString"):
            raise GeospatialInputError("Give two points, or one line to measure along.")
        return {"measured": "along the line", "distance": length_quantity(_geodesic_length(start))}
    if start.geom_type != "Point" or end.geom_type != "Point":
        raise GeospatialInputError(
            "measure_distance takes two points. For the distance between other shapes use relate_geometries."
        )
    _forward, _back, meters = GEOD.inv(start.x, start.y, end.x, end.y)
    return {"measured": "between the two points", "distance": length_quantity(meters)}


def measure_geometry(geometry):
    """What a point, line or polygon measures: area and perimeter, or length, with its extent."""
    kind = geometry.geom_type
    notes = []
    result = {
        "geometry_type": kind,
        "part_count": len(_parts(geometry)),
        "vertex_count": _vertex_count(geometry),
        "bounding_box": _bounding_box(geometry),
    }
    if kind in ("Polygon", "MultiPolygon"):
        rings = [ring for polygon in _polygons(geometry) for ring in _rings(polygon)]
        result["area"] = area_quantity(_geodesic_area(geometry))
        result["perimeter"] = length_quantity(sum(_line_length(ring.coords) for ring in rings))
        result["hole_count"] = len(rings) - len(_polygons(geometry))
        if any(
            abs(abs(first[0]) - 180) < 1e-9 and abs(abs(second[0]) - 180) < 1e-9 and first != second
            for ring in rings for first, second in zip(ring.coords, ring.coords[1:])
        ):
            notes.append("The perimeter includes edges along the 180th meridian, where the shape may have been cut.")
    elif kind in ("LineString", "MultiLineString"):
        result["length"] = length_quantity(_geodesic_length(geometry))
    try:
        plane = LocalPlane([geometry])
        centre = plane.to_plane(geometry).centroid
        result["centroid"] = {
            "position": plane.to_position(centre), "method": plane.method, "order": "longitude, latitude",
        }
    except GeospatialInputError:
        notes.append("The shape is too wide for a centroid to be computed.")
    if notes:
        result["notes"] = notes
    return result


# ---------------------------------------------------------------------------
# The local plane
# ---------------------------------------------------------------------------

def _tangential_error(radius):
    """How much longer than the ground a tangential distance is at this distance from the centre."""
    angle = radius / MEAN_RADIUS_METERS
    return angle / math.sin(angle) - 1 if angle > 1e-9 else 0.0


def _divided(first, second):
    """An edge as positions no more than DENSIFY_METERS apart, both ends included.

    Always divided from the same end, so an edge that two shapes share is the same edge in both.
    """
    if first == second:
        return [first, second]
    if max(abs(first[0] - second[0]), abs(first[1] - second[1])) <= SHORT_EDGE_DEGREES:
        return [first, second]
    start, end = sorted((first, second))
    meters = GEOD.inv(*start, *end)[2]
    pieces = math.ceil(meters / DENSIFY_METERS)
    between = GEOD.npts(*start, *end, pieces - 1) if pieces > 1 else []
    path = [start, *between, end]
    return path if start == first else path[::-1]


def _densified(positions, budget):
    positions = [tuple(position[:2]) for position in positions]
    if len(positions) < 2:
        return positions
    result = [positions[0]]
    for first, second in zip(positions, positions[1:]):
        result.extend(_divided(first, second)[1:])
        if len(result) > budget:
            raise GeospatialInputError("The shape has too many long edges to compute with.", error_type="too_large")
    return result


class LocalPlane:
    """An azimuthal equidistant projection centred on some geometries."""

    def __init__(self, geometries, reach=0.0):
        """``reach`` is how far past the geometries the result can go, such as a buffer's distance."""
        coordinates = [
            (float(x), float(y)) for geometry in geometries for x, y in shapely.get_coordinates(geometry)
        ]
        self._centre_on(self._mean_position(coordinates))
        # Centre on the middle of the extent, not on where the vertices are densest.
        x, y = self._forward.transform([c[0] for c in coordinates], [c[1] for c in coordinates])
        if not all(map(math.isfinite, [*x, *y])):
            raise self._too_wide()
        self._centre_on(self._inverse.transform((min(x) + max(x)) / 2, (min(y) + max(y)) / 2))
        count = len(coordinates)
        radii = GEOD.inv([self.longitude] * count, [self.latitude] * count, *map(list, zip(*coordinates)))[2]
        self.radius = max(radii)
        if self.radius > MAX_LOCAL_RADIUS_METERS:
            raise self._too_wide()
        # Distances from the centre are exact, so a point's own buffer has no scale error.
        self.scale_error = 0.0 if self.radius < PRECISION_METERS else _tangential_error(self.radius + reach)
        self.method = (
            f"planar, azimuthal equidistant projection centred on {self.longitude:.4f}, {self.latitude:.4f}"
        )

    @staticmethod
    def _too_wide():
        return GeospatialInputError(
            f"The shapes together are more than {2 * MAX_LOCAL_RADIUS_METERS // 1000:,} km across, which is too wide to "
            "compute this accurately. Use a smaller area. Distances between points and the area of each shape can "
            "still be measured.",
            error_type="too_wide",
        )

    @staticmethod
    def _mean_position(coordinates):
        x = y = z = 0.0
        for longitude, latitude in coordinates:
            across, up = math.radians(longitude), math.radians(latitude)
            x += math.cos(up) * math.cos(across)
            y += math.cos(up) * math.sin(across)
            z += math.sin(up)
        if math.sqrt(x * x + y * y + z * z) < 1e-9 * len(coordinates):
            return coordinates[0]
        return math.degrees(math.atan2(y, x)), math.degrees(math.atan2(z, math.hypot(x, y)))

    def _centre_on(self, position):
        self.longitude, self.latitude = position
        plane = CRS.from_dict({
            "proj": "aeqd", "lat_0": self.latitude, "lon_0": self.longitude, "datum": "WGS84", "units": "m",
        })
        self._forward = Transformer.from_crs(WGS84, plane, always_xy=True)
        self._inverse = Transformer.from_crs(plane, WGS84, always_xy=True)

    def describe(self):
        return {
            "method": self.method,
            "centre": [round(self.longitude, RESULT_DECIMALS), round(self.latitude, RESULT_DECIMALS)],
            "largest_scale_error": quantity(
                float(f"{self.scale_error * 100:.3g}"), "%", "computed for the extent of the shapes",
            ),
        }

    def _project(self, geometry):
        """The geometry on the plane with its long edges divided, valid there or not, and its parts."""
        budget = MAX_DENSIFIED_VERTICES

        def project(positions):
            dense = _densified(positions, budget)
            x, y = self._forward.transform([c[0] for c in dense], [c[1] for c in dense])
            return list(zip(x, y))

        flat = []
        for part in _flattened(geometry):
            if part.geom_type == "Polygon":
                shell, *holes = [project(ring.coords) for ring in _rings(part)]
                flat.append(Polygon(shell, holes))
            elif part.geom_type == "Point":
                flat.append(Point(project(part.coords)[0]))
            else:
                flat.append(LineString(project(part.coords)))
            if sum(_vertex_count(item) for item in flat) > budget:
                raise GeospatialInputError("The shape has too many long edges to compute with.", error_type="too_large")
        if len(flat) == 1:
            return flat[0], flat
        kinds = {item.geom_type for item in flat}
        if kinds == {"Polygon"}:
            return MultiPolygon(flat), flat
        return (shapely.union_all(flat) if len(kinds) == 1 else GeometryCollection(flat)), flat

    def to_plane(self, geometry):
        result, flat = self._project(geometry)
        if result.is_valid:
            return result
        if not _on_seam(geometry):
            raise GeospatialInputError(
                f"A shape is not valid once its edges follow the ground: {explain_validity(result)}.",
                error_type="invalid_geometry",
            )
        # A flat map cuts a shape at the 180th meridian. On this plane the two sides meet again.
        joined = shapely.union_all([shapely.make_valid(part, method="structure", keep_collapsed=False) for part in flat])
        return MultiPolygon(_polygons(joined)) if len(_polygons(joined)) > 1 else _polygons(joined)[0]

    def to_plane_many(self, geometries, *, for_ranking=False):
        """Stored shapes on the plane, with how many were repaired and how many reach too far to place.

        A shape that can't be placed is None. Shapes here are only tested against a place or ranked by
        distance, never measured, so one that is not valid is repaired and counted. ``for_ranking`` is for
        distances from the centre, which hold much further out than a test of one shape against another.
        """
        placed = np.array([None] * len(geometries), dtype=object)
        present = [index for index, geometry in enumerate(geometries) if geometry is not None and not geometry.is_empty]
        if not present:
            return placed, 0, 0
        shapes = np.array([None] * len(present), dtype=object)
        shapes[:] = [geometries[index] for index in present]
        coordinates, owner = shapely.get_coordinates(shapes, return_index=True)
        steps = np.abs(np.diff(coordinates, axis=0)).max(axis=1) if len(coordinates) > 1 else np.array([])
        long_edged = np.unique(owner[1:][(owner[1:] == owner[:-1]) & (steps > SHORT_EDGE_DEGREES)])
        flat = shapely.transform(
            shapes, lambda values: np.column_stack(self._forward.transform(values[:, 0], values[:, 1])),
        )
        for index in long_edged:
            flat[index] = self._project(shapes[index])[0]
        x_y, owner = shapely.get_coordinates(flat, return_index=True)
        reach = np.zeros(len(flat))
        np.maximum.at(reach, owner, np.nan_to_num(np.hypot(x_y[:, 0], x_y[:, 1]), nan=np.inf, posinf=np.inf))
        far = reach > (MAX_RANKED_METERS if for_ranking else MAX_PLANE_REACH_METERS)
        broken = ~shapely.is_valid(flat) & ~far
        flat[broken] = shapely.make_valid(flat[broken])
        if for_ranking:
            # So far out, a ring round the centre can be one round the other side of the Earth.
            distant = (reach > MAX_PLANE_REACH_METERS) & ~far
            far[distant] = shapely.intersects(flat[distant], Point(0, 0))
        flat[far] = None
        placed[present] = flat
        # A shape cut at the 180th meridian is only joined again here. It was valid in the file.
        repaired = sum(_validity_problem(shapes[index]) is not None for index in np.flatnonzero(broken))
        return placed, int(repaired), int(far.sum())

    def search_area(self, geometry, meters=0.0):
        """The place on the plane that features are tested against, widened by a distance when one is given."""
        flat = self.to_plane(geometry)
        return flat.buffer(meters, quad_segs=BUFFER_QUARTER_SEGMENTS) if meters else flat

    def search_boxes(self, area):
        """Boxes in degrees that hold the whole of a place, for finding candidates by their extent."""
        margin = area.buffer(max(1.0, math.sqrt(area.area) * 1e-3), quad_segs=2)
        return [part.bounds for part in self._geojson_parts(margin)]

    @staticmethod
    def meeting(shapes, area):
        shapely.prepare(area)
        return shapely.intersects(area, shapes)

    @staticmethod
    def covered_by(shapes, area):
        """Which shapes lie inside the area. One that follows its edge to the centimetre is inside."""
        area = area.buffer(PRECISION_METERS)
        shapely.prepare(area)
        return shapely.covers(area, shapes)

    @staticmethod
    def distances_from_centre(shapes):
        """Ground metres from the centre to each shape. This projection keeps distances from its centre."""
        return shapely.distance(Point(0, 0), shapes)

    def to_position(self, point):
        longitude, latitude = self._inverse.transform(point.x, point.y)
        return [round(longitude, RESULT_DECIMALS), round(latitude, RESULT_DECIMALS)]

    def ground_distance(self, first, second):
        """Geodesic metres between two points on the plane."""
        return GEOD.inv(*self._inverse.transform(first.x, first.y), *self._inverse.transform(second.x, second.y))[2]

    def _to_degrees(self, positions):
        longitudes, latitudes = self._inverse.transform([p[0] for p in positions], [p[1] for p in positions])
        return list(zip(longitudes, latitudes))

    def geodesic_area(self, geometry):
        """The geodesic area of a shape on the plane, from its rings before they are cut for a map."""
        total = 0.0
        for polygon in _polygons(geometry):
            shell, *holes = [_ring_measure(self._to_degrees(ring.coords))[0] for ring in _rings(polygon)]
            total += shell - sum(holes)
        return max(total, 0.0)

    def geodesic_length(self, geometry):
        return sum(
            _line_length(self._to_degrees(part.coords)) for part in _parts(geometry) if part.geom_type == "LineString"
        )

    def _geojson_parts(self, geometry):
        """The polygons of a shape on the plane in degrees, cut at the 180th meridian."""
        pieces = []
        for polygon in _polygons(geometry):
            rings = [_unwrapped(self._to_degrees(ring.coords)) for ring in _rings(polygon)]
            shell = rings[0]
            turn = shell[-1][0] - shell[0][0]
            if abs(turn) > 1:
                pole = Point(self._forward.transform(0.0, 90.0))
                latitude = 90.0 if polygon.contains(pole) else -90.0
                shell = [*shell, (shell[-1][0], latitude), (shell[0][0], latitude), shell[0]]
            middle = (min(x for x, _y in shell) + max(x for x, _y in shell)) / 2
            flat = Polygon(shell, [_shift(ring, middle) for ring in rings[1:]])
            west, _south, east, _north = flat.bounds
            if west >= -180 and east <= 180:
                pieces.append(flat)
                continue
            cut = []
            for turns in range(math.floor((west + 180) / 360), math.ceil((east + 180) / 360)):
                window = box(-180 + 360 * turns, -90, 180 + 360 * turns, 90)
                cut.extend(
                    shapely.transform(piece, lambda c, shift=360 * turns: c - [shift, 0])
                    for piece in _polygons(flat.intersection(window))
                )
            # A ring round a pole starts at any longitude, so its two pieces can meet inside the map.
            pieces.extend(_polygons(shapely.union_all(cut)))
        return pieces

    def to_geojson(self, geometry):
        """A polygon on the plane as a GeoJSON geometry, cut at the 180th meridian as RFC 7946 asks."""
        rounded = [shapely.set_precision(piece, 10 ** -RESULT_DECIMALS) for piece in self._geojson_parts(geometry)]
        polygons = [part for piece in rounded for part in _polygons(piece) if not part.is_empty]
        if not polygons:
            raise GeospatialInputError("The result is too small to write as a shape.", error_type="too_small")
        result = shapely.orient_polygons(polygons[0] if len(polygons) == 1 else MultiPolygon(polygons))
        return json.loads(json.dumps(mapping(result)))


def parse_meters(value, name, *, allow_zero=False):
    try:
        meters = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise GeospatialInputError(f"{name} must be a number of metres.") from exc
    if isinstance(value, bool) or not math.isfinite(meters) or meters < 0 or (meters == 0 and not allow_zero):
        raise GeospatialInputError(f"{name} must be a number of metres greater than zero.")
    if meters > MAX_BUFFER_METERS:
        raise GeospatialInputError(f"{name} can be at most {MAX_BUFFER_METERS // 1000:,} km.", error_type="too_large")
    return meters


def buffer_geometry(geometry, meters):
    """The area within a ground distance of a geometry."""
    plane = LocalPlane([geometry], reach=meters)
    buffered = plane.to_plane(geometry).buffer(meters, quad_segs=BUFFER_QUARTER_SEGMENTS)
    vertices = _vertex_count(buffered)
    if vertices > MAX_RESULT_VERTICES:
        raise GeospatialInputError(
            f"The buffer would have {vertices:,} vertices. The limit is {MAX_RESULT_VERTICES:,}. Use a simpler shape.",
            error_type="too_large",
        )
    result = {"geometry": plane.to_geojson(buffered)} if vertices <= MAX_RETURNED_VERTICES else {
        "geometry": None,
        "notes": [
            f"The buffer has {vertices:,} vertices, more than the {MAX_RETURNED_VERTICES:,} that are returned, so its shape "
            "is left out. To compare it with another shape, use relate_geometries with buffer_a_meters."
        ],
    }
    return {
        **result,
        "vertex_count": vertices,
        "distance": length_quantity(meters, plane.method),
        "area": area_quantity(plane.geodesic_area(buffered), "geodesic area of a planar buffer, WGS 84 ellipsoid"),
        "projection": plane.describe(),
    }


# ---------------------------------------------------------------------------
# How two geometries relate
# ---------------------------------------------------------------------------

def _snapped(geometry):
    """The shape on a one-centimetre grid, or as it is when that would lose it."""
    snapped = shapely.set_precision(geometry, PRECISION_METERS)
    return geometry if snapped.is_empty else snapped


def _dimension(geometry):
    return int(shapely.get_dimensions(geometry))


def _share(part, whole):
    return quantity(float(f"{min(part / whole, 1.0) * 100:.6g}"), "%", "ratio of geodesic areas")


def relate_geometries(first, second, *, buffer_a_meters=0.0):
    """How A and B lie to each other: the tests, the overlap and the shortest distance.

    With ``buffer_a_meters`` A is widened by that distance first, so an agent asking how much of a buffer
    overlaps an area never has to copy the buffer's coordinates from one call into the next.
    """
    plane = LocalPlane([first, second], reach=buffer_a_meters)
    flat_a, flat_b = plane.to_plane(first), plane.to_plane(second)
    if buffer_a_meters:
        flat_a = flat_a.buffer(buffer_a_meters, quad_segs=BUFFER_QUARTER_SEGMENTS)
    a, b = _snapped(flat_a), _snapped(flat_b)
    intersects = bool(a.intersects(b))
    result = {
        "a_contains_b": bool(a.contains(b)),
        "b_contains_a": bool(b.contains(a)),
        "intersects": intersects,
        "touches_only": bool(a.touches(b)),
        "disjoint": not intersects,
        "tests_method": f"{plane.method}; positions compared to {PRECISION_METERS * 100:g} cm",
    }
    if buffer_a_meters:
        result["a_buffered_by"] = length_quantity(buffer_a_meters, plane.method)
        result["buffered_a_area"] = area_quantity(
            plane.geodesic_area(flat_a), "geodesic area of a planar buffer, WGS 84 ellipsoid",
        )

    if intersects:
        result["minimum_distance"] = length_quantity(0.0, "the shapes meet")
    else:
        near_a, near_b = nearest_points(flat_a, flat_b)
        result["minimum_distance"] = length_quantity(
            plane.ground_distance(near_a, near_b), "geodesic between the nearest positions, WGS 84 ellipsoid",
        )
        result["nearest_position_on_a"] = plane.to_position(near_a)
        result["nearest_position_on_b"] = plane.to_position(near_b)

    overlap = shapely.intersection(a, b) if intersects else None
    dimensions = _dimension(a), _dimension(b)
    if min(dimensions) == 2:
        area = plane.geodesic_area(overlap) if overlap is not None else 0.0
        result["overlap_area"] = area_quantity(area, "geodesic area of a planar intersection, WGS 84 ellipsoid")
        result["overlap_share_of_a"] = _share(area, plane.geodesic_area(a))
        result["overlap_share_of_b"] = _share(area, plane.geodesic_area(b))
    elif sorted(dimensions) == [1, 2]:
        meters = plane.geodesic_length(overlap) if overlap is not None else 0.0
        result["length_inside"] = length_quantity(meters, "geodesic length of a planar intersection, WGS 84 ellipsoid")
    result["projection"] = plane.describe()
    return result


# ---------------------------------------------------------------------------
# Coordinate systems
# ---------------------------------------------------------------------------

def _coordinate_system(value, name):
    """A coordinate system from its authority code. Definitions and file names are not accepted."""
    text = str(value or "").strip()
    if _CRS84.fullmatch(text):
        return WGS84
    match = _CRS_CODE.fullmatch(text)
    if match is None:
        raise GeospatialInputError(f"{name} must be a code such as EPSG:4326 or EPSG:32610.")
    authority = (match[1] or "EPSG").upper()
    try:
        crs = CRS.from_authority(authority, match[2])
    except ProjError as exc:
        raise GeospatialInputError(f"{name} names {authority}:{match[2]}, which is not a known coordinate system.") from exc
    if crs.is_compound:
        crs = crs.sub_crs_list[0]
    if not (crs.is_geographic or crs.is_projected):
        raise GeospatialInputError(f"{name} names {crs.name}, which is not a system of map positions.")
    return crs.to_2d()


def _describe_system(crs, code):
    unit = crs.axis_info[0].unit_name if crs.axis_info else "degree"
    order = "longitude, latitude" if crs.is_geographic else "easting, northing"
    authority = crs.to_authority()
    return {"code": ":".join(authority) if authority else str(code).strip(), "name": crs.name, "unit": unit, "order": order}


def _positions_to_convert(value):
    data = _load_json(value, "coordinates_json")
    if isinstance(data, dict):
        data = data.get("coordinates") if data.get("type") in ("Point", "MultiPoint", "LineString") else None
    if isinstance(data, list) and data and not isinstance(data[0], list):
        data = [data]
    if not isinstance(data, list) or not data:
        raise GeospatialInputError("coordinates_json must be one position [x, y] or a list of positions.")
    if len(data) > MAX_CONVERTED_POSITIONS:
        raise GeospatialInputError(
            f"coordinates_json has {len(data):,} positions. The limit is {MAX_CONVERTED_POSITIONS:,}.", error_type="too_large",
        )
    positions = []
    for index, item in enumerate(data):
        if not isinstance(item, list) or len(item) < 2 or any(
            isinstance(number, bool) or not isinstance(number, (int, float)) for number in item[:2]
        ):
            raise GeospatialInputError(f"coordinates_json[{index}] must be a position [x, y] of numbers.")
        try:
            positions.append((float(item[0]), float(item[1])))
        except OverflowError as exc:
            raise GeospatialInputError(f"coordinates_json[{index}] has a number that is too large.") from exc
    return positions


def _outside_area_of_use(crs, positions):
    """How many longitude and latitude positions lie outside where a system is meant to be used."""
    area = crs.area_of_use
    if area is None:
        return 0

    def inside(longitude, latitude):
        across = (
            area.west <= longitude <= area.east if area.west <= area.east
            else longitude >= area.west or longitude <= area.east
        )
        return across and area.south <= latitude <= area.north

    return sum(not inside(*position) for position in positions)


def convert_coordinates(coordinates, from_crs, to_crs):
    """Positions in another coordinate system, with the transformation used and its stated accuracy."""
    source, target = _coordinate_system(from_crs, "from_crs"), _coordinate_system(to_crs, "to_crs")
    positions = _positions_to_convert(coordinates)
    source_text, target_text = _describe_system(source, from_crs), _describe_system(target, to_crs)
    try:
        transformer = Transformer.from_crs(source, target, always_xy=True)
        x, y = transformer.transform([p[0] for p in positions], [p[1] for p in positions])
        operation = transformer.get_last_used_operation()
        degrees = Transformer.from_crs(source, WGS84, always_xy=True).transform(
            [p[0] for p in positions], [p[1] for p in positions],
        )
    except (ProjError, OverflowError) as exc:
        raise GeospatialInputError(
            f"These coordinates can't be converted from {source_text['name']} to {target_text['name']}."
        ) from exc
    bad = next((index for index, pair in enumerate(zip(x, y)) if not all(map(math.isfinite, pair))), None)
    if bad is not None:
        raise GeospatialInputError(
            f"Position {bad} can't be converted from {source_text['name']} to {target_text['name']}. "
            "Check the coordinate system and that x comes before y."
        )
    decimals = 9 if target.is_geographic else 4
    accuracy = operation.accuracy
    result = {
        "coordinates": [[round(across, decimals), round(up, decimals)] for across, up in zip(x, y)],
        "from": source_text,
        "to": target_text,
        "method": operation.description.replace(" (with axis order normalized for visualization)", ""),
        "stated_accuracy": (
            quantity(accuracy, "m", "as PROJ states for this transformation") if accuracy is not None and accuracy >= 0
            else None
        ),
    }
    notes = [
        f"{count} of {len(positions)} position(s) lie outside the area {crs.name} is meant for, so check the codes."
        for crs in (source, target)
        if (count := _outside_area_of_use(crs, zip(*degrees)))
    ]
    if notes:
        result["notes"] = notes
    return result
