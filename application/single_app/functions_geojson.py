# functions_geojson.py
"""
GeoJSON (RFC 7946) validation and index-text extraction.

A GeoJSON upload is validated against the RFC 7946 structure (a FeatureCollection, a
Feature or a bare Geometry), then turned into search chunks the model can use: a file
summary (root type, feature count, geometry types, bounding box, collection members),
followed by one record per feature with its id, properties, geometry type, bounding box,
vertex count and exact coordinates. A feature whose record would not fit in one chunk
keeps its summary and states that its coordinates were left out of the index; the full
geometry stays in the stored source file.
"""

import json
import math

from public_errors import PublicValueError


GEOJSON_EXTENSION = "geojson"
GEOJSON_MIME_TYPE = "application/geo+json"
# RFC 7946 fixes the coordinate reference system: WGS 84 longitude and latitude.
GEOJSON_CRS = "EPSG:4326"

GEOJSON_POSITION_GEOMETRY_TYPES = frozenset({
    "Point",
    "MultiPoint",
    "LineString",
    "MultiLineString",
    "Polygon",
    "MultiPolygon",
})
GEOJSON_GEOMETRY_TYPES = GEOJSON_POSITION_GEOMETRY_TYPES | {"GeometryCollection"}
GEOJSON_ROOT_TYPES = GEOJSON_GEOMETRY_TYPES | {"Feature", "FeatureCollection"}

# Members RFC 7946 defines on a GeoJSON object; anything else on the root is a foreign
# member, which the summary reports because files use them for labels and provenance.
_DEFINED_ROOT_MEMBERS = frozenset({"type", "features", "geometry", "geometries", "properties", "id", "bbox", "coordinates"})

# Depth of nested arrays below "coordinates" for each geometry type.
_COORDINATE_DEPTH = {
    "Point": 0,
    "MultiPoint": 1,
    "LineString": 1,
    "MultiLineString": 2,
    "Polygon": 2,
    "MultiPolygon": 3,
}


class GeoJsonValidationError(PublicValueError):
    """Raised when a document is not valid RFC 7946 GeoJSON.

    The message names the failing member and is written for the person who uploaded the file.
    """


def _is_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    # An integer has no upper bound in JSON; math.isfinite would overflow on a very large one.
    return isinstance(value, int) or math.isfinite(value)


def _shown(value):
    """A short form of a value from the file, for an error message."""
    text = repr(value)
    return text if len(text) <= 40 else f"{text[:40]}..."


def _validate_position(position, path):
    if not isinstance(position, list) or len(position) < 2:
        raise GeoJsonValidationError(f"{path} must be a position: an array of longitude, latitude and optional altitude.")
    if not all(_is_number(value) for value in position):
        raise GeoJsonValidationError(f"{path} must contain only finite numbers.")
    longitude, latitude = position[0], position[1]
    if not -180 <= longitude <= 180:
        raise GeoJsonValidationError(
            f"{path} has longitude {_shown(longitude)}, outside -180..180. GeoJSON coordinates must be WGS 84 longitude/latitude."
        )
    if not -90 <= latitude <= 90:
        raise GeoJsonValidationError(
            f"{path} has latitude {_shown(latitude)}, outside -90..90. GeoJSON coordinates must be WGS 84 longitude/latitude."
        )


def _validate_position_list(positions, path, minimum):
    if not isinstance(positions, list):
        raise GeoJsonValidationError(f"{path} must be an array of positions.")
    if len(positions) < minimum:
        raise GeoJsonValidationError(f"{path} must contain at least {minimum} positions.")
    for index, position in enumerate(positions):
        _validate_position(position, f"{path}[{index}]")


def _validate_linear_ring(ring, path):
    _validate_position_list(ring, path, 4)
    if ring[0][:2] != ring[-1][:2]:
        raise GeoJsonValidationError(f"{path} is a polygon ring whose first and last positions differ; rings must be closed.")


def _validate_polygon_rings(rings, path):
    if not isinstance(rings, list) or not rings:
        raise GeoJsonValidationError(f"{path} must be a non-empty array of linear rings.")
    for index, ring in enumerate(rings):
        _validate_linear_ring(ring, f"{path}[{index}]")


def _validate_coordinates(geometry_type, coordinates, path):
    if geometry_type == "Point":
        _validate_position(coordinates, path)
    elif geometry_type == "MultiPoint":
        _validate_position_list(coordinates, path, 0)
    elif geometry_type == "LineString":
        _validate_position_list(coordinates, path, 2)
    elif geometry_type == "MultiLineString":
        if not isinstance(coordinates, list):
            raise GeoJsonValidationError(f"{path} must be an array of line strings.")
        for index, line in enumerate(coordinates):
            _validate_position_list(line, f"{path}[{index}]", 2)
    elif geometry_type == "Polygon":
        _validate_polygon_rings(coordinates, path)
    elif geometry_type == "MultiPolygon":
        if not isinstance(coordinates, list):
            raise GeoJsonValidationError(f"{path} must be an array of polygons.")
        for index, polygon in enumerate(coordinates):
            _validate_polygon_rings(polygon, f"{path}[{index}]")


def _validate_geometry(geometry, path):
    if not isinstance(geometry, dict):
        raise GeoJsonValidationError(f"{path} must be a geometry object or null.")
    geometry_type = geometry.get("type")
    if not isinstance(geometry_type, str) or geometry_type not in GEOJSON_GEOMETRY_TYPES:
        raise GeoJsonValidationError(
            f"{path}.type is {_shown(geometry_type)}; expected one of {', '.join(sorted(GEOJSON_GEOMETRY_TYPES))}."
        )
    if geometry_type == "GeometryCollection":
        geometries = geometry.get("geometries")
        if not isinstance(geometries, list):
            raise GeoJsonValidationError(f"{path}.geometries must be an array of geometry objects.")
        for index, member in enumerate(geometries):
            _validate_geometry(member, f"{path}.geometries[{index}]")
        return
    if "coordinates" not in geometry:
        raise GeoJsonValidationError(f"{path}.coordinates is required for a {geometry_type}.")
    _validate_coordinates(geometry_type, geometry["coordinates"], f"{path}.coordinates")


def _validate_feature(feature, path):
    if not isinstance(feature, dict) or feature.get("type") != "Feature":
        raise GeoJsonValidationError(f"{path} must be an object with type \"Feature\".")
    if "geometry" not in feature:
        raise GeoJsonValidationError(f"{path}.geometry is required (it may be null).")
    if feature["geometry"] is not None:
        _validate_geometry(feature["geometry"], f"{path}.geometry")
    properties = feature.get("properties")
    if properties is not None and not isinstance(properties, dict):
        raise GeoJsonValidationError(f"{path}.properties must be an object or null.")
    feature_id = feature.get("id")
    if feature_id is not None and not (isinstance(feature_id, str) or _is_number(feature_id)):
        raise GeoJsonValidationError(f"{path}.id must be a string or a number.")


def validate_geojson(data):
    """Validate a parsed document as RFC 7946 GeoJSON. Returns the root type."""
    if not isinstance(data, dict):
        raise GeoJsonValidationError("A GeoJSON document must be a JSON object.")
    root_type = data.get("type")
    if not isinstance(root_type, str) or root_type not in GEOJSON_ROOT_TYPES:
        raise GeoJsonValidationError(
            f"The root type is {_shown(root_type)}; expected FeatureCollection, Feature or a geometry type."
        )
    if root_type == "FeatureCollection":
        features = data.get("features")
        if not isinstance(features, list):
            raise GeoJsonValidationError("features must be an array of Feature objects.")
        for index, feature in enumerate(features):
            _validate_feature(feature, f"features[{index}]")
    elif root_type == "Feature":
        _validate_feature(data, "feature")
    else:
        _validate_geometry(data, "geometry")
    return root_type


def _parse_geojson_text(text):
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise GeoJsonValidationError(f"The file is not valid JSON: {exc}") from exc
    except ValueError as exc:
        raise GeoJsonValidationError("The file is not valid JSON: it holds a number with too many digits.") from exc
    except RecursionError as exc:
        raise GeoJsonValidationError("The file is nested too deeply to read.") from exc


def load_geojson_text(text):
    """Parse and validate GeoJSON text, returning the parsed document."""
    data = _parse_geojson_text(text)
    try:
        validate_geojson(data)
    except RecursionError as exc:
        raise GeoJsonValidationError("The file is nested too deeply to read.") from exc
    return data


def parse_geojson_file(file_path):
    """Read and parse a GeoJSON file without validating it."""
    with open(file_path, "r", encoding="utf-8-sig") as handle:
        return _parse_geojson_text(handle.read())


def load_geojson_file(file_path):
    """Read, parse and validate a GeoJSON file (UTF-8, with or without a byte-order mark)."""
    with open(file_path, "r", encoding="utf-8-sig") as handle:
        return load_geojson_text(handle.read())


def _iter_positions(geometry_type, coordinates):
    depth = _COORDINATE_DEPTH[geometry_type]
    stack = [(coordinates, depth)]
    while stack:
        value, remaining = stack.pop()
        if remaining == 0:
            yield value
        else:
            for item in reversed(value):
                stack.append((item, remaining - 1))


def _geometry_positions(geometry):
    if not geometry:
        return
    if geometry["type"] == "GeometryCollection":
        for member in geometry["geometries"]:
            yield from _geometry_positions(member)
        return
    yield from _iter_positions(geometry["type"], geometry["coordinates"])


def _bbox(positions):
    west = south = east = north = None
    count = 0
    for position in positions:
        longitude, latitude = position[0], position[1]
        count += 1
        west = longitude if west is None else min(west, longitude)
        east = longitude if east is None else max(east, longitude)
        south = latitude if south is None else min(south, latitude)
        north = latitude if north is None else max(north, latitude)
    if count == 0:
        return None, 0
    return [west, south, east, north], count


def _geometry_label(geometry):
    if not geometry:
        return "none (null geometry)"
    if geometry["type"] == "GeometryCollection":
        members = ", ".join(_geometry_label(member) for member in geometry["geometries"])
        return f"GeometryCollection({members})"
    return geometry["type"]


def _geometry_coordinates(geometry):
    if geometry["type"] == "GeometryCollection":
        return [
            {"type": member["type"], "coordinates": _geometry_coordinates(member)}
            for member in geometry["geometries"]
        ]
    return geometry["coordinates"]


def _compact_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _root_features(data):
    root_type = data["type"]
    if root_type == "FeatureCollection":
        return data["features"]
    if root_type == "Feature":
        return [data]
    return [{"type": "Feature", "geometry": data, "properties": None}]


def _geometry_type_counts(features):
    counts = {}
    for feature in features:
        label = feature["geometry"]["type"] if feature.get("geometry") else "null"
        counts[label] = counts.get(label, 0) + 1
    return counts


def summarize_geojson(data):
    """Return a structured summary of a validated GeoJSON document."""
    features = _root_features(data)
    all_positions = (
        position
        for feature in features
        for position in _geometry_positions(feature.get("geometry"))
    )
    bbox, vertex_count = _bbox(all_positions)
    # A dict keeps first-seen order and stays fast for wide attribute tables.
    property_keys = {}
    for feature in features:
        property_keys.update(dict.fromkeys(feature.get("properties") or {}))
    foreign_members = {
        key: value for key, value in data.items()
        if key not in _DEFINED_ROOT_MEMBERS
    } if data["type"] == "FeatureCollection" else {}
    return {
        "root_type": data["type"],
        "feature_count": len(features),
        "geometry_type_counts": _geometry_type_counts(features),
        "bbox": bbox,
        "declared_bbox": data.get("bbox"),
        "vertex_count": vertex_count,
        "property_keys": list(property_keys),
        "collection_members": foreign_members,
    }


def geojson_document_metadata(summary):
    """Return the shared geospatial fields stored on the document record.

    geo_bbox is [west, south, east, north] over every position in the file, or None when
    the file holds no positions. geo_geometry_types lists the geometry types present, sorted,
    without the null geometry. Every geospatial format writes these four fields.
    """
    return {
        "geo_bbox": summary["bbox"],
        "geo_feature_count": summary["feature_count"],
        "geo_geometry_types": sorted(
            geometry_type for geometry_type in summary["geometry_type_counts"] if geometry_type != "null"
        ),
        "geo_crs": GEOJSON_CRS,
    }


def _summary_text(file_name, summary, source_format, source_lines):
    geometry_counts = ", ".join(
        f"{geometry_type} {count}" for geometry_type, count in summary["geometry_type_counts"].items()
    ) or "none"
    lines = [
        f"{source_format} file: {file_name}",
        f"Root type: {summary['root_type']}",
        f"Feature count: {summary['feature_count']}",
        f"Geometry types: {geometry_counts}",
        f"Total vertices: {summary['vertex_count']}",
        "Coordinate reference: WGS 84 longitude/latitude (RFC 7946); each position is [longitude, latitude].",
    ]
    if summary["bbox"]:
        lines.append(f"Bounding box [west, south, east, north]: {_compact_json(summary['bbox'])}")
    if summary["declared_bbox"] is not None:
        lines.append(f"Declared bbox member: {_compact_json(summary['declared_bbox'])}")
    if summary["property_keys"]:
        lines.append(f"Feature property keys: {', '.join(str(key) for key in summary['property_keys'])}")
    if summary["collection_members"]:
        lines.append(f"Collection members: {_compact_json(summary['collection_members'])}")
    lines.extend(source_lines)
    return "\n".join(lines)


def _feature_record(feature, index, total, include_coordinates):
    geometry = feature.get("geometry")
    bbox, vertex_count = _bbox(_geometry_positions(geometry))
    lines = [f"Feature {index} of {total}"]
    if feature.get("id") is not None:
        lines.append(f"id: {feature['id']}")
    if isinstance(feature.get("layer"), str):
        lines.append(f"layer: {feature['layer']}")
    lines.append(f"geometry: {_geometry_label(geometry)}")
    if bbox:
        lines.append(f"bbox [west, south, east, north]: {_compact_json(bbox)}")
    lines.append(f"vertices: {vertex_count}")
    lines.append(f"properties: {_compact_json(feature.get('properties') or {})}")
    if geometry:
        if include_coordinates:
            lines.append(f"coordinates: {_compact_json(_geometry_coordinates(geometry))}")
        else:
            lines.append(
                "coordinates: not in this index entry because the geometry is larger than one chunk; "
                "the bbox above bounds it and the stored file keeps the full geometry."
            )
    return "\n".join(lines)


def build_geojson_chunks(data, file_name, max_chunk_chars, source_format="GeoJSON", source_lines=()):
    """
    Build the search chunks for a validated GeoJSON document.

    The first chunk is the file summary. Feature records follow, packed in file order into
    chunks no longer than max_chunk_chars; each chunk names the file and its feature range so
    it stands alone when retrieved. A feature record that cannot fit in one chunk with its
    coordinates is indexed without them. source_format names the format the file was uploaded in,
    and source_lines are added to the summary.
    """
    max_chunk_chars = max(1, int(max_chunk_chars))
    features = _root_features(data)
    total = len(features)
    chunks = [_summary_text(file_name, summarize_geojson(data), source_format, source_lines)]

    records = []
    for index, feature in enumerate(features, start=1):
        record = _feature_record(feature, index, total, include_coordinates=True)
        header_allowance = len(_chunk_header(source_format, file_name, index, index, total)) + 1
        if len(record) + header_allowance > max_chunk_chars:
            record = _feature_record(feature, index, total, include_coordinates=False)
        records.append((index, record))

    pending = []
    pending_length = 0
    for index, record in records:
        first_index = pending[0][0] if pending else index
        header_length = len(_chunk_header(source_format, file_name, first_index, index, total)) + 1
        added_length = len(record) + (2 if pending else 0)
        if pending and header_length + pending_length + added_length > max_chunk_chars:
            chunks.append(_join_chunk(source_format, file_name, pending, total))
            pending = []
            pending_length = 0
            added_length = len(record)
        pending.append((index, record))
        pending_length += added_length
    if pending:
        chunks.append(_join_chunk(source_format, file_name, pending, total))
    return chunks


def _chunk_header(source_format, file_name, first_index, last_index, total):
    if first_index == last_index:
        return f"{source_format} file {file_name}, feature {first_index} of {total}:"
    return f"{source_format} file {file_name}, features {first_index}-{last_index} of {total}:"


def _join_chunk(source_format, file_name, pending, total):
    header = _chunk_header(source_format, file_name, pending[0][0], pending[-1][0], total)
    return header + "\n" + "\n\n".join(record for _, record in pending)


def render_geojson_text(data, file_name, source_format="GeoJSON", source_lines=()):
    """Render the whole document as one text block, for inline chat attachments."""
    return "\n\n".join(build_geojson_chunks(data, file_name, 10 ** 9, source_format, source_lines))
