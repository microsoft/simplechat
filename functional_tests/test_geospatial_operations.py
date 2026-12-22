#!/usr/bin/env python3
# test_geospatial_operations.py
"""
Functional test for the spatial calculations behind the Geospatial action.
Version: 1.0.369
Implemented in: 1.0.369

This test ensures that distances and areas match published geodesic values, that buffers and overlaps
are right at any latitude, across the 180th meridian and round a pole, that every number names its unit
and method, and that a shape that is not valid, too large or too wide is reported and never guessed at.
"""

import json
import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))

import functions_geospatial_operations as spatial  # noqa: E402
from functions_geojson import validate_geojson  # noqa: E402

# GeographicLib's published example for its Planimeter: the coast of Antarctica, round the pole.
ANTARCTICA = [
    [-58, -63.1], [-74, -72.9], [-102, -71.9], [-102, -74.9], [-131, -74.3], [-163, -77.5], [163, -77.4],
    [172, -71.7], [140, -65.9], [113, -65.7], [88, -66.6], [59, -66.9], [25, -69.8], [-4, -70.0], [-14, -71.0],
    [-33, -77.3], [-46, -77.9], [-61, -74.7], [-58, -63.1],
]
WGS84_AREA = 510_065_621_724_088.4  # the whole ellipsoid, square metres


def polygon(*ring):
    return {"type": "Polygon", "coordinates": [[list(position) for position in ring]]}


def square(west, south, east, north):
    return polygon((west, south), (east, south), (east, north), (west, north), (west, south))


def read(value, **options):
    return spatial.parse_geometry(value, "shape", **options).shape


def dms(degrees, minutes, seconds):
    return math.copysign(abs(degrees) + minutes / 60 + seconds / 3600, degrees)


@pytest.mark.parametrize("start, end, metres, tolerance", [
    # Geoscience Australia's worked example: Flinders Peak to Buninyong.
    ([dms(144, 25, 29.52440), dms(-37, 57, 3.72030)], [dms(143, 55, 35.38390), dms(-37, 39, 10.15610)], 54972.271, 0.001),
    # GeographicLib's GeodSolve example: New York to London.
    ([-73.8, 40.6], [-0.5, 51.6], 5551759.400, 0.001),
    # One degree of longitude on the equator: the equatorial radius times pi / 180.
    ([179.5, 0], [-179.5, 0], 6378137 * math.pi / 180, 0.001),
    # Pole to pole is half the meridian ellipse.
    ([10, -90], [50, 90], 20003931.4586, 0.001),
])
def test_distances_match_published_values(start, end, metres, tolerance):
    distance = spatial.measure_distance(read(start), read(end))["distance"]
    assert distance["value"] == pytest.approx(metres, abs=tolerance)
    assert distance["unit"] == "m" and distance["method"] == spatial.GEODESIC
    assert distance["also"]["km"] == pytest.approx(metres / 1000, rel=1e-7)
    assert distance["also"]["mi"] == pytest.approx(metres / 1609.344, rel=1e-7)


def test_a_line_is_measured_along_its_path():
    line = {"type": "LineString", "coordinates": [[-122, 47], [-121, 47], [-122, 47]]}
    there = spatial.measure_distance(read([-122, 47]), read([-121, 47]))["distance"]["value"]
    assert spatial.measure_distance(read(line))["distance"]["value"] == pytest.approx(2 * there, abs=0.01)
    with pytest.raises(spatial.GeospatialInputError, match="two points"):
        spatial.measure_distance(read([-122, 47]))
    with pytest.raises(spatial.GeospatialInputError, match="relate_geometries"):
        spatial.measure_distance(read(line), read([-122, 47]))


def test_a_polygon_round_a_pole_matches_the_published_area():
    measured = spatial.measure_geometry(read(polygon(*ANTARCTICA)))
    assert measured["area"]["value"] == pytest.approx(13662703680020.1, abs=1)
    assert measured["perimeter"]["value"] == pytest.approx(16831067.893, abs=0.001)
    assert measured["bounding_box"] == [-180.0, -90.0, 180.0, -63.1]


def test_an_octant_of_the_ellipsoid_is_an_eighth_of_its_area():
    octant = spatial.measure_geometry(read(polygon((0, 0), (90, 0), (0, 90), (0, 0))))
    assert octant["area"]["value"] == pytest.approx(WGS84_AREA / 8, rel=1e-9)
    # The way a ring was drawn is not part of its size.
    assert spatial.measure_geometry(read(polygon((0, 0), (0, 90), (90, 0), (0, 0))))["area"] == octant["area"]


def test_a_hole_is_taken_out_and_adds_to_the_perimeter():
    outer, hole = square(-122, 47, -121, 48), square(-121.6, 47.4, -121.4, 47.6)
    holed = {"type": "Polygon", "coordinates": [outer["coordinates"][0], hole["coordinates"][0]]}
    whole, inner, result = (spatial.measure_geometry(read(shape)) for shape in (outer, hole, holed))
    assert result["area"]["value"] == pytest.approx(whole["area"]["value"] - inner["area"]["value"], abs=0.01)
    assert result["perimeter"]["value"] == pytest.approx(whole["perimeter"]["value"] + inner["perimeter"]["value"], abs=0.01)
    assert result["hole_count"] == 1


def test_a_shape_across_the_180th_meridian_is_not_taken_for_the_rest_of_the_world():
    crossing = spatial.measure_geometry(read(square(179, 10, -179, 11)))
    same_size = spatial.measure_geometry(read(square(0, 10, 2, 11)))
    assert crossing["area"]["value"] == pytest.approx(same_size["area"]["value"], rel=1e-9)
    assert crossing["bounding_box"] == [179.0, 10.0, -179.0, 11.0]
    assert abs(crossing["centroid"]["position"][0]) == pytest.approx(180, abs=1e-6)
    cut = {"type": "MultiPolygon", "coordinates": [
        square(179, 10, 180, 11)["coordinates"], square(-180, 10, -179, 11)["coordinates"],
    ]}
    result = spatial.measure_geometry(read(cut))
    assert result["bounding_box"] == [179.0, 10.0, -179.0, 11.0]
    assert any("180th meridian" in note for note in result["notes"])


@pytest.mark.parametrize("position", [[0, 0], [-122.3, 47.6], [15.6, 78.2], [179.99, -45], [0, 90], [30, -89.98]])
@pytest.mark.parametrize("metres", [50, 5_000, 400_000])
def test_every_edge_of_a_buffer_is_at_the_stated_distance(position, metres):
    result = spatial.buffer_geometry(read(position), metres)
    geometry = result["geometry"]
    validate_geojson(geometry)
    assert spatial.shape(geometry).is_valid
    distances = [
        spatial.GEOD.inv(*position, *vertex)[2]
        for part in ([geometry["coordinates"]] if geometry["type"] == "Polygon" else geometry["coordinates"])
        for ring in part for vertex in ring
        # Where a map cuts the shape, its edge is the 180th meridian or the pole and not the buffer's.
        if abs(vertex[0]) < 180 and abs(vertex[1]) < 90
    ]
    # Rounding to seven decimals moves a position by up to a centimetre.
    assert distances and all(metres * 0.9994 - 0.02 <= distance <= metres + 0.02 for distance in distances)
    # A spherical cap of the same radius, to the ellipsoid's difference from a sphere.
    cap = 2 * math.pi * spatial.MEAN_RADIUS_METERS ** 2 * (1 - math.cos(metres / spatial.MEAN_RADIUS_METERS))
    assert result["area"]["value"] == pytest.approx(cap, rel=0.002)
    assert result["projection"]["largest_scale_error"]["value"] == 0


def test_a_buffer_round_a_wide_shape_states_its_error():
    line = {"type": "LineString", "coordinates": [[-120, 45], [-110, 45]]}
    result = spatial.buffer_geometry(read(line), 1000)
    error = result["projection"]["largest_scale_error"]
    assert 0 < error["value"] < 0.2 and error["unit"] == "%"
    assert "azimuthal equidistant" in result["distance"]["method"]
    # The buffer follows the ground's shortest path between the ends, not the 45th parallel.
    middle = spatial.GEOD.npts(-120, 45, -110, 45, 1)[0]
    assert spatial.shape(result["geometry"]).contains(spatial.Point(middle))
    assert not spatial.shape(result["geometry"]).contains(spatial.Point(-115, 45))


def test_overlap_and_shares():
    a, b = read(square(-122, 47, -121, 48)), read(square(-121.5, 47, -120.5, 48))
    result = spatial.relate_geometries(a, b)
    expected = spatial.measure_geometry(read(square(-121.5, 47, -121, 48)))["area"]["value"]
    # The top and bottom edges of A and B are different paths over the ground, a few metres apart.
    assert result["overlap_area"]["value"] == pytest.approx(expected, rel=0.005)
    assert result["overlap_share_of_a"]["value"] == pytest.approx(50, abs=0.3)
    assert result["intersects"] and not result["touches_only"] and not result["a_contains_b"]
    inside = spatial.relate_geometries(a, read(square(-121.6, 47.4, -121.4, 47.6)))
    assert inside["a_contains_b"] and not inside["b_contains_a"]
    assert inside["overlap_share_of_b"]["value"] == pytest.approx(100, abs=0.001)


def test_shapes_that_share_an_edge_only_touch():
    result = spatial.relate_geometries(read(square(-122, 47, -121, 48)), read(square(-121, 47, -120, 48)))
    assert result["touches_only"] and result["intersects"] and not result["disjoint"]
    assert result["overlap_area"]["value"] == 0


def test_the_shortest_distance_is_on_the_ground():
    result = spatial.relate_geometries(read([-123, 47.5]), read(square(-122, 47, -121, 48)))
    assert result["disjoint"] and not result["intersects"]
    nearest = result["nearest_position_on_b"]
    assert nearest[0] == pytest.approx(-122, abs=0.001)
    assert result["minimum_distance"]["value"] == pytest.approx(spatial.GEOD.inv(-123, 47.5, *nearest)[2], abs=0.05)
    edge = [spatial.GEOD.inv(-123, 47.5, -122, 47 + step / 1000)[2] for step in range(1001)]
    assert result["minimum_distance"]["value"] == pytest.approx(min(edge), rel=1e-4)


def test_a_buffer_is_compared_without_copying_it():
    site, area = read([-122.02, 47.5]), read(square(-122, 47, -121, 48))
    assert spatial.relate_geometries(site, area)["disjoint"]
    result = spatial.relate_geometries(site, area, buffer_a_meters=5_000)
    copied = spatial.relate_geometries(read(spatial.buffer_geometry(site, 5_000)["geometry"]), area)
    assert result["intersects"] and 20 < result["overlap_share_of_a"]["value"] < 50
    assert result["overlap_area"]["value"] == pytest.approx(copied["overlap_area"]["value"], rel=1e-4)
    assert result["a_buffered_by"]["value"] == 5_000


def test_a_line_inside_an_area():
    line = {"type": "LineString", "coordinates": [[-121.8, 47.5], [-121.2, 47.5]]}
    result = spatial.relate_geometries(read(line), read(square(-122, 47, -121, 48)))
    assert result["b_contains_a"] and "overlap_area" not in result
    assert result["length_inside"]["value"] == pytest.approx(
        spatial.measure_distance(read(line))["distance"]["value"], rel=1e-5,
    )


def test_a_shape_cut_at_the_180th_meridian_is_whole_again_on_the_plane():
    cut = {"type": "MultiPolygon", "coordinates": [
        square(179, 10, 180, 11)["coordinates"], square(-180, 10, -179, 11)["coordinates"],
    ]}
    assert spatial.relate_geometries(read(cut), read(square(179.5, 10.4, -179.5, 10.6)))["a_contains_b"]


BOW_TIE = polygon((0, 0), (1, 1), (1, 0), (0, 1), (0, 0))


def test_a_shape_that_is_not_valid_is_reported_and_only_repaired_when_asked():
    with pytest.raises(spatial.GeospatialInputError, match="Self-intersection") as refused:
        read(BOW_TIE)
    assert refused.value.error_type == "invalid_geometry" and "repair" in str(refused.value)
    parsed = spatial.parse_geometry(BOW_TIE, "shape", repair=True)
    assert parsed.shape.is_valid and "Self-intersection" in parsed.notes[0] and "2 part(s)" in parsed.notes[0]

    open_ring = polygon((0, 0), (1, 0), (1, 1), (0, 1))
    with pytest.raises(spatial.GeospatialInputError, match="closed"):
        read(open_ring)
    parsed = spatial.parse_geometry(open_ring, "shape", repair=True)
    assert "1 open ring was closed" in parsed.notes[0]
    assert spatial.measure_geometry(parsed.shape) == spatial.measure_geometry(read(square(0, 0, 1, 1)))


@pytest.mark.parametrize("value, message", [
    ("not json", "must be JSON"),
    ({"type": "Point", "coordinates": [200, 10]}, "outside -180..180"),
    ({"type": "Point", "coordinates": [47.6, -122.3]}, "outside -90..90"),
    ({"type": "Point", "coordinates": ["a", 1]}, "finite numbers"),
    ({"type": "FeatureCollection", "features": []}, "not a FeatureCollection"),
    ({"type": "GeometryCollection", "geometries": []}, "not a GeometryCollection"),
    ({"type": "Feature", "geometry": None, "properties": {}}, "must be a GeoJSON geometry"),
    ({"type": "MultiPoint", "coordinates": []}, "no positions"),
    pytest.param("[" * 100_000, "must be JSON", id="nested-too-deeply"),
])
def test_an_unreadable_geometry_is_refused(value, message):
    with pytest.raises(spatial.GeospatialInputError, match=message):
        read(value)


def test_limits_are_stated():
    ring = [[math.cos(2 * math.pi * step / 200), math.sin(2 * math.pi * step / 200)] for step in range(200)]
    with pytest.raises(spatial.GeospatialInputError, match="201 vertices. The limit is 200") as refused:
        read(polygon(*ring, ring[0]), max_vertices=200)
    assert refused.value.error_type == "too_large"
    with pytest.raises(spatial.GeospatialInputError, match="KB of text"):
        read(" " * (spatial.MAX_INPUT_CHARACTERS + 1))
    with pytest.raises(spatial.GeospatialInputError, match="too wide") as refused:
        spatial.relate_geometries(read([-122, 47]), read([0, 51]))
    assert refused.value.error_type == "too_wide"
    # A shape too wide for the plane is still measured on the ellipsoid.
    assert "centroid" not in spatial.measure_geometry(read(square(-60, -30, 60, 30)))
    for value in (0, -5, "far", float("nan"), True):
        with pytest.raises(spatial.GeospatialInputError, match="greater than zero|number of metres"):
            spatial.parse_meters(value, "meters")
    with pytest.raises(spatial.GeospatialInputError, match="at most 1,000 km"):
        spatial.parse_meters(1_000_001, "meters")


def test_a_very_large_buffer_is_described_and_not_returned():
    points = [[-122 + column / 100, 47 + row / 100] for column in range(10) for row in range(10)]
    result = spatial.buffer_geometry(read({"type": "MultiPoint", "coordinates": points}), 100)
    assert result["geometry"] is None and result["vertex_count"] > spatial.MAX_RETURNED_VERTICES
    assert result["area"]["value"] > 0 and "relate_geometries" in result["notes"][0]


def _bare_numbers(value, path=""):
    """Every measured number that is not inside a quantity."""
    if isinstance(value, dict):
        if set(value) >= {"value", "unit", "method"}:
            return []
        return [found for key, item in value.items() for found in _bare_numbers(item, f"{path}.{key}")]
    if isinstance(value, float):
        return [path]
    return []


def test_every_number_names_its_unit_and_method():
    a, b = read(square(-122, 47, -121, 48)), read(square(-121.5, 47.2, -120, 47.6))
    line = read({"type": "LineString", "coordinates": [[-123, 47], [-122, 47.5]]})
    results = [
        spatial.measure_distance(line), spatial.measure_geometry(a), spatial.measure_geometry(line),
        spatial.buffer_geometry(line, 500), spatial.relate_geometries(a, b, buffer_a_meters=10),
        spatial.relate_geometries(line, b), spatial.convert_coordinates([-122, 47], "EPSG:4267", "EPSG:4326"),
    ]
    for result in results:
        assert _bare_numbers(result) == []
        json.dumps(result, allow_nan=False)


def test_coordinates_are_converted_with_the_method_and_accuracy_stated():
    # The central meridian of UTM zone 10 has easting 500,000; the equator has northing 0.
    result = spatial.convert_coordinates("[-123, 0]", "EPSG:4326", "EPSG:32610")
    assert result["coordinates"][0] == pytest.approx([500_000, 0], abs=0.001)
    assert result["to"] == {"code": "EPSG:32610", "name": "WGS 84 / UTM zone 10N", "unit": "metre", "order": "easting, northing"}
    back = spatial.convert_coordinates([[550_364.0021, 5_272_060.9005]], "32610", "WGS84")
    assert back["coordinates"][0] == pytest.approx([-122.33, 47.6], abs=1e-8)
    assert back["to"]["order"] == "longitude, latitude"
    nad27 = spatial.convert_coordinates([[-122.33, 47.6]], "EPSG:4267", "EPSG:4326")
    assert nad27["stated_accuracy"]["value"] > 0 and nad27["stated_accuracy"]["unit"] == "m"
    assert "NAD27" in nad27["method"]


@pytest.mark.parametrize("code", [
    "+proj=longlat +nadgrids=/etc/passwd", "+init=/etc/passwd:1", 'GEOGCS["x"]', "EPSG:999999", "somewhere", "", None,
    "EPSG:5703",
])
def test_only_a_known_code_names_a_coordinate_system(code):
    with pytest.raises(spatial.GeospatialInputError, match="from_crs"):
        spatial.convert_coordinates([0, 0], code, "EPSG:4326")


def test_a_position_outside_a_system_is_noted_or_refused():
    result = spatial.convert_coordinates([[-122, 47], [10, 47]], "EPSG:4326", "EPSG:32610")
    assert "1 of 2 position(s)" in result["notes"][0]
    with pytest.raises(spatial.GeospatialInputError, match="can't be converted"):
        spatial.convert_coordinates([[1e30, 1e30]], "EPSG:32610", "EPSG:4326")
    with pytest.raises(spatial.GeospatialInputError, match="limit is 1,000"):
        spatial.convert_coordinates([[0, 0]] * 1001, "EPSG:4326", "EPSG:3857")


def test_the_projection_library_may_not_use_the_network():
    from pyproj.network import is_network_enabled

    assert not is_network_enabled()


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
