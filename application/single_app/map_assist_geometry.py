# map_assist_geometry.py
"""Where Ask AI on a map may take a position from.

The model never writes a coordinate. It names a source, and the numbers come from there: a place that was looked up
in this request, a feature or an imagery layer already on the map, or a longitude and latitude the person typed. A
path or an area can be made of several of those points. Anything else is refused with ``no_coordinate_source``, so a
place can't be added from what the model remembers about where it is.
"""

import math
import re
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

NO_COORDINATE_SOURCE = "no_coordinate_source"
LOOKUP_AMBIGUOUS = "lookup_ambiguous"
MAX_JOINED_POINTS = 100
EARTH_RADIUS_M = 6371008.8

# A typed number, with a W or S after it when it is written that way: 122.33° W.
_TYPED_NUMBER = re.compile(r"(?<![\w.])([-+\u2212]?\d{1,3}(?:\.\d+)?)(?![\d.]*\d)\s*°?\s*([NSEWnsew]\b)?")

Point = List[float]
Bounds = List[float]


class SourceRefused(ValueError):
    """A position without a source it may have. The message is safe to show and tells the model what to use."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _refuse(message: str) -> SourceRefused:
    return SourceRefused(NO_COORDINATE_SOURCE, message)


def typed_pairs(texts: Sequence[str]) -> set:
    """Every two numbers the person typed next to each other, in both orders."""
    pairs = set()
    for text in texts:
        numbers = []
        for match in _TYPED_NUMBER.finditer(text or ""):
            value = float(match.group(1).replace("\u2212", "-"))
            if (match.group(2) or "").upper() in ("S", "W"):
                value = -abs(value)
            numbers.append((value, match.start(), match.end()))
        for (left, _, end), (right, start, _) in zip(numbers, numbers[1:]):
            # Next to each other means nothing but punctuation or a label such as "lon" between them.
            if len(text[end:start]) <= 16:
                pairs.update(((left, right), (right, left)))
    return pairs


def geometry_points(geometry: Mapping[str, Any]) -> List[Point]:
    coordinates = geometry["coordinates"]
    if geometry["type"] == "Point":
        return [list(coordinates)]
    return [list(point) for point in (coordinates[0] if geometry["type"] == "Polygon" else coordinates)]


def points_bounds(points: Sequence[Point]) -> Bounds:
    longitudes, latitudes = [point[0] for point in points], [point[1] for point in points]
    return [min(longitudes), min(latitudes), max(longitudes), max(latitudes)]


def bounds_center(bounds: Bounds) -> Point:
    west, south, east, north = bounds
    return [round((west + east) / 2, 6), round((south + north) / 2, 6)]


def geometry_center(geometry: Mapping[str, Any]) -> Point:
    return bounds_center(points_bounds(geometry_points(geometry)))


def distance_m(left: Point, right: Point) -> int:
    """Straight-line distance over the ground between two points, in meters."""
    lon1, lat1, lon2, lat2 = map(math.radians, (*left, *right))
    chord = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return round(2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(chord))))


class CoordinateSources:
    """The sources one request may use. Lookups are added as they are made."""

    def __init__(
        self,
        typed: Sequence[str],
        find_feature: Callable[[str], Optional[Mapping[str, Any]]],
        layers: Mapping[str, Mapping[str, Any]],
        offered: Sequence[str] = (),
    ):
        self._pairs = typed_pairs(typed)
        self._find_feature = find_feature
        self._layers = layers
        # What earlier replies in this thread said. A match listed there is one the person has seen and can mean.
        self._offered = "\n".join(offered)
        self._lookups: Dict[str, Mapping[str, Any]] = {}

    def add_lookup(self, result: Mapping[str, Any]) -> str:
        key = f"K{len(self._lookups) + 1}"
        self._lookups[key] = result
        return key

    def ambiguous_matches(self) -> List[Mapping[str, Any]]:
        """The matches of every lookup that could mean more than one place."""
        return [match for result in self._lookups.values() if result.get("resolution") == "ambiguous" for match in result["matches"]]

    def resolve(self, source: Any) -> Tuple[Dict[str, Any], Optional[Dict[str, str]]]:
        """The geometry a source stands for, and the record it came from when it was looked up."""
        kind = source.get("type") if isinstance(source, dict) else None
        readers = {
            "lookup": self._lookup, "feature": self._feature, "layer": self._layer, "typed": self._typed, "points": self._points,
        }
        if kind not in readers:
            raise _refuse(
                "A position must name its source: a place found with find_place, a feature or layer on the map, or a longitude "
                "and latitude the person typed. Coordinates can't be given directly or from memory.",
            )
        return readers[kind](source)

    def point(self, source: Any) -> Point:
        geometry, _ = self.resolve(source)
        return geometry_center(geometry)

    def _lookup(self, source: Dict[str, Any]):
        result = self._lookups.get(str(source.get("lookup") or ""))
        if result is None:
            raise _refuse("That lookup wasn't made in this request. Use find_place first and name the id it returns.")
        matches, index = result["matches"], source.get("match", 0)
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(matches):
            raise _refuse("The lookup has no such match.")
        match = matches[index]
        settled = result.get("resolution") == "single" and index == 0
        if not settled and not (match.get("description") and match["description"] in self._offered):
            raise SourceRefused(
                LOOKUP_AMBIGUOUS, "More than one place could be meant. Ask the person which one, and make no change until they say.",
            )
        return {"type": "Point", "coordinates": [match["longitude"], match["latitude"]]}, dict(match["source"])

    def _feature(self, source: Dict[str, Any]):
        feature = self._find_feature(str(source.get("feature_id") or ""))
        if feature is None:
            raise _refuse("That feature isn't on this map.")
        geometry = feature["geometry"]
        if source.get("as", "same") == "center":
            return {"type": "Point", "coordinates": geometry_center(geometry)}, None
        return {"type": geometry["type"], "coordinates": geometry["coordinates"]}, None

    def _layer(self, source: Dict[str, Any]):
        layer = self._layers.get(str(source.get("layer_id") or ""))
        if layer is None:
            raise _refuse("That imagery layer isn't on this map.")
        west, south, east, north = layer["bounds"]
        if source.get("as", "bounds") == "center":
            return {"type": "Point", "coordinates": bounds_center(layer["bounds"])}, None
        ring = [[west, south], [east, south], [east, north], [west, north], [west, south]]
        return {"type": "Polygon", "coordinates": [ring]}, None

    def _typed(self, source: Dict[str, Any]):
        longitude, latitude = source.get("longitude"), source.get("latitude")
        numbers = all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in (longitude, latitude))
        if not numbers or (float(longitude), float(latitude)) not in self._pairs:
            raise _refuse(
                "The person didn't type that longitude and latitude. Use the numbers exactly as they typed them, or look the place up.",
            )
        return {"type": "Point", "coordinates": [longitude, latitude]}, None

    def _points(self, source: Dict[str, Any]):
        shape, parts = source.get("shape"), source.get("of")
        if shape not in ("path", "area") or not isinstance(parts, list) or not 2 <= len(parts) <= MAX_JOINED_POINTS:
            raise _refuse(f"points needs shape path or area, and of with 2 to {MAX_JOINED_POINTS} sources.")
        if any(isinstance(part, dict) and part.get("type") == "points" for part in parts):
            raise _refuse("Each source in of must be one place, feature, layer or typed position.")
        points = [self.point(part) for part in parts]
        if shape == "path":
            return {"type": "LineString", "coordinates": points}, None
        return {"type": "Polygon", "coordinates": [points]}, None
