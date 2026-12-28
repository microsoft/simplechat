# geospatial_plugin.py
"""
Geospatial action: distances, areas, buffers and overlaps computed in code, and shapes saved as a file.

The arithmetic is in ``functions_geospatial_operations``, reading the features of an uploaded map file is in
``functions_geospatial_features``, and the values of an uploaded GeoTIFF in ``functions_raster_layers``. Each
calculation reads its arguments, runs and returns numbers that name their unit and method. ``create_geojson_file``
saves features as a GeoJSON file in the conversation (functions_action_files). Nothing is sent anywhere.
"""

import json
import logging
from typing import Any, Dict, List, Optional

from semantic_kernel.functions import kernel_function

from content_screening.contracts import ScreeningError
from functions_action_files import ActionFileError, action_file_name, save_action_file
from functions_appinsights import log_event
from functions_authentication import get_current_user_id
from functions_call_outcomes import failed_result
from functions_geospatial_features import (
    MAX_REFERENCED_VERTICES,
    find_features,
    nearest_features,
    open_feature_store,
    referenced_geometry,
    summarize_features,
)
from functions_geospatial_operations import (
    GeospatialInputError,
    buffer_geometry,
    convert_coordinates,
    feature_collection,
    measure_distance,
    measure_geometry,
    parse_geometry,
    parse_meters,
    relate_geometries,
)
from functions_published_files import GENERATED_FILE_KEY
from functions_raster_layers import RasterLayerError, raster_statistics, raster_values
from functions_raster_tiles import MAX_VALUE_POINTS
from functions_settings import get_settings
from geospatial_settings import (
    GEOSPATIAL_DISPLAY_NAME,
    GEOSPATIAL_PLUGIN_TYPE,
    GEOSPATIAL_SWITCHED_OFF_MESSAGE,
    is_geospatial_enabled,
    normalize_feature_limit,
    normalize_vertex_limit,
)
from semantic_kernel_plugins.base_plugin import BasePlugin
from semantic_kernel_plugins.plugin_invocation_logger import plugin_function_logger


CALCULATION_NAMES = (
    "measure_distance", "measure_geometry", "buffer_geometry", "relate_geometries", "convert_coordinates",
    "find_features", "summarize_features", "nearest_features", "raster_values", "raster_statistics",
)
FUNCTION_NAMES = (*CALCULATION_NAMES, "create_geojson_file")
GEOJSON_FORMAT = "geojson"


_REFERENCE_HELP = (
    " Instead of a geometry you can name a feature of an uploaded map file, as {\"document_id\": \"...\", \"feature\": 12}, "
    "with the number find_features or nearest_features returned. Do that rather than copying its coordinates."
)
_FILTER_HELP = (
    "filter_json is a JSON object whose parts must all hold: layer, a layer's name; properties, such as "
    "{\"priority\": {\"in\": [\"High\"]}, \"acres\": {\"gte\": 10}}, with eq, ne, lt, lte, gt, gte, in and contains; and at "
    "most one place, which is within or intersects with a GeoJSON geometry, or within_distance, such as "
    "{\"geometry\": {...}, \"meters\": 500}."
)


def _feature_reference(value: Any) -> Optional[Dict[str, Any]]:
    """``{"document_id": ..., "feature": n}`` when that is what the argument is, else None."""
    if isinstance(value, str) and "document_id" in value[:200]:
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return None
    return value if isinstance(value, dict) and "document_id" in value and "type" not in value else None


def _positions(value: Any) -> List[List[float]]:
    """Up to MAX_VALUE_POINTS [longitude, latitude] positions, from one or a list of them."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError) as exc:
            raise GeospatialInputError("locations_json must be a [longitude, latitude] position or a list of them.") from exc
    if isinstance(value, list) and value and not isinstance(value[0], (list, dict)):
        value = [value]
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_VALUE_POINTS:
        raise GeospatialInputError(f"locations_json takes 1 to {MAX_VALUE_POINTS} positions.")
    points = [parse_geometry(position, "locations_json").shape for position in value]
    if any(point.geom_type != "Point" for point in points):
        raise GeospatialInputError("locations_json takes positions, not lines or areas.")
    return [[point.x, point.y] for point in points]


class GeospatialPlugin(BasePlugin):
    READ_ONLY_FUNCTIONS = frozenset(CALCULATION_NAMES)
    PUBLISHED_FILE_FORMATS = {"create_geojson_file": (GEOJSON_FORMAT,)}

    def __init__(self, manifest: Optional[Dict[str, Any]] = None):
        super().__init__(manifest)
        self.manifest = manifest or {}

    def get_functions(self) -> List[str]:
        return list(FUNCTION_NAMES)

    @property
    def display_name(self) -> str:
        return GEOSPATIAL_DISPLAY_NAME

    @property
    def metadata(self) -> Dict[str, Any]:
        return {
            "name": self.manifest.get("name", GEOSPATIAL_PLUGIN_TYPE),
            "type": GEOSPATIAL_PLUGIN_TYPE,
            "description": (
                "Compute distances, areas, buffers and overlaps of points, lines and areas on the ground, find, count "
                "and rank the features of an uploaded map file, read values from an uploaded GeoTIFF, and convert coordinates between systems. Every number names its unit and method. Use it instead of working out "
                "a distance or an area from coordinates. It can also save points, lines and areas as a GeoJSON file."
            ),
            "methods": [
                {
                    "name": name,
                    "description": str(getattr(getattr(self, name), "__kernel_function_description__", "") or ""),
                    "parameters": [],
                    "returns": {
                        "type": "dict",
                        "description": "Numbers with their unit and method." if name in CALCULATION_NAMES
                        else "The saved file.",
                    },
                }
                for name in FUNCTION_NAMES
            ],
        }

    def _answer(self, operation: str, compute: Any) -> Dict[str, Any]:
        """Run one calculation and state what it came to. ``compute`` takes a reader of geometry arguments."""
        notes: List[str] = []
        try:
            settings = get_settings()
            if not is_geospatial_enabled(settings):
                return failed_result({"success": False, "error": GEOSPATIAL_SWITCHED_OFF_MESSAGE, "error_type": "turned_off"})
            max_vertices = normalize_vertex_limit(settings.get("geospatial_max_vertices"))

            stores: Dict[str, Any] = {}

            def read(value: Any, name: str, repair: bool = False):
                reference, most = _feature_reference(value), max_vertices
                if reference is not None:
                    document_id = str(reference["document_id"])
                    if document_id not in stores:
                        stores[document_id] = open_feature_store(document_id, get_current_user_id())
                    store, file_name = stores[document_id]
                    value, most = referenced_geometry(store, reference.get("feature"), file_name), MAX_REFERENCED_VERTICES
                parsed = parse_geometry(value, name, max_vertices=most, repair=repair is True)
                notes.extend(parsed.notes)
                return parsed.shape

            result = compute(read)
            notes.extend(result.pop("notes", []))
            return {
                "success": True,
                **result,
                **({"notes": notes} if notes else {}),
                "source_action_name": str(self.manifest.get("name") or GEOSPATIAL_PLUGIN_TYPE),
            }
        except GeospatialInputError as exc:
            return failed_result({"success": False, "error": exc.public_message, "error_type": exc.error_type})
        except ActionFileError as exc:
            return failed_result({"success": False, "error": exc.public_message, "error_type": "file_not_saved"})
        except RasterLayerError as exc:
            return failed_result({"success": False, "error": exc.public_message, "error_type": exc.error_type})
        except ScreeningError as exc:
            return failed_result({"success": False, "error": exc.public_message, "error_type": exc.code})
        except Exception as exc:
            # The coordinates can be sensitive, so neither they nor the library's message is logged.
            log_event(
                "[GEOSPATIAL] A calculation failed unexpectedly",
                extra={"operation": operation, "error_type": type(exc).__name__},
                level=logging.ERROR,
            )
            return failed_result({
                "success": False, "error": "The calculation failed unexpectedly.", "error_type": "unexpected",
            })

    @plugin_function_logger("GeospatialPlugin", log_content=False)
    @kernel_function(
        description=(
            "Distance over the ground between two points, or the length along a line. from_json and to_json are each a "
            "[longitude, latitude] position or a GeoJSON Point, in WGS 84. To measure along a line, pass a GeoJSON "
            "LineString as from_json and leave to_json empty. Returns metres, with kilometres, miles, nautical miles "
            "and feet. This is a straight line over the ground, not a travel distance. Quote the numbers as returned "
            "and never work out a distance from coordinates yourself."
        )
    )
    def measure_distance(self, from_json: str, to_json: str = "") -> dict:
        def compute(read):
            end = read(to_json, "to_json") if to_json not in (None, "") else None
            return measure_distance(read(from_json, "from_json"), end)

        return self._answer("measure_distance", compute)

    @plugin_function_logger("GeospatialPlugin", log_content=False)
    @kernel_function(
        description=(
            "Measure one shape: the area and perimeter of a polygon, or the length of a line, with its vertex count, "
            "bounding box and centroid. geometry_json is a GeoJSON geometry or Feature in WGS 84 with [longitude, "
            "latitude] positions. Area is in square metres, with hectares, square kilometres, acres and square miles. "
            "A bounding box whose west is greater than its east crosses the 180th meridian. A shape that is not valid "
            "is reported and not measured; set repair to true to fix it, and say in the answer what was changed."
            + _REFERENCE_HELP
        )
    )
    def measure_geometry(self, geometry_json: str, repair: bool = False) -> dict:
        return self._answer(
            "measure_geometry", lambda read: measure_geometry(read(geometry_json, "geometry_json", repair)),
        )

    @plugin_function_logger("GeospatialPlugin", log_content=False)
    @kernel_function(
        description=(
            "The area within a distance of a point, line or polygon, as a GeoJSON polygon that can be drawn on a map. "
            "geometry_json is a GeoJSON geometry in WGS 84; meters is the distance over the ground, up to 1,000,000. "
            "To find how much of a buffer overlaps another shape, call relate_geometries with buffer_a_meters instead: "
            "do not copy the buffer's coordinates from here."
        )
    )
    def buffer_geometry(self, geometry_json: str, meters: float, repair: bool = False) -> dict:
        return self._answer(
            "buffer_geometry",
            lambda read: buffer_geometry(read(geometry_json, "geometry_json", repair), parse_meters(meters, "meters")),
        )

    @plugin_function_logger("GeospatialPlugin", log_content=False)
    @kernel_function(
        description=(
            "How two shapes lie to each other: whether A contains B, B contains A, they intersect, only touch, or are "
            "apart; the area they share and what share of each that is; and the shortest distance between them with the "
            "nearest position on each. a_json and b_json are GeoJSON geometries in WGS 84. Set buffer_a_meters to widen "
            "A by a distance first, for questions such as 'how much of the 500 m buffer is protected land'. The two "
            "shapes together may be up to 2,000 km across."
            + _REFERENCE_HELP
        )
    )
    def relate_geometries(
        self, a_json: str, b_json: str, buffer_a_meters: float = 0, repair: bool = False,
    ) -> dict:
        return self._answer(
            "relate_geometries",
            lambda read: relate_geometries(
                read(a_json, "a_json", repair), read(b_json, "b_json", repair),
                buffer_a_meters=parse_meters(buffer_a_meters or 0, "buffer_a_meters", allow_zero=True),
            ),
        )

    @plugin_function_logger("GeospatialPlugin", log_content=False)
    @kernel_function(
        description=(
            "Convert positions from one coordinate system to another. coordinates_json is one position [x, y] or a list "
            "of up to 1,000: longitude before latitude, or easting before northing. from_crs and to_crs are codes such "
            "as EPSG:4326 (WGS 84), EPSG:32610 (UTM zone 10N) or EPSG:4267 (NAD27); ask for the code when it is not "
            "known, and never guess it. Returns the positions, their unit and order, the transformation used and its "
            "stated accuracy, which must be passed on when it is given."
        )
    )
    def convert_coordinates(self, coordinates_json: str, from_crs: str, to_crs: str) -> dict:
        return self._answer(
            "convert_coordinates", lambda _read: convert_coordinates(coordinates_json, from_crs, to_crs),
        )

    def _file_answer(self, operation: str, document_id: str, compute: Any) -> Dict[str, Any]:
        """Run one read of an uploaded map file. ``compute`` takes its features, the reader and the most to return."""
        def read_file(read):
            store, file_name = open_feature_store(document_id, get_current_user_id())
            most = normalize_feature_limit(get_settings().get("geospatial_max_features_returned"))
            return {"document_id": str(document_id).strip(), "file_name": file_name, **compute(store, read, most)}

        return self._answer(operation, read_file)

    @plugin_function_logger("GeospatialPlugin", log_content=False)
    @kernel_function(
        description=(
            "Find the features of an uploaded map file (GeoJSON, KML, GPX, GeoPackage or shapefile) by place and by "
            "property. document_id is the file's document id. "
            + _FILTER_HELP +
            " Call summarize_features first to learn the file's layers, properties and values. Returns match_count, which "
            "counts every match, and one page of features with their number, properties, extent and area or length; "
            "pass next_offset as offset for more. Leave include_geometry false unless the coordinates will be drawn or "
            "shown: to calculate with a feature, name it by its number instead."
        )
    )
    def find_features(
        self, document_id: str, filter_json: str = "", limit: int = 50, offset: int = 0, include_geometry: bool = False,
    ) -> dict:
        return self._file_answer(
            "find_features", document_id,
            lambda store, read, most: find_features(
                store, filter_json, read, limit=min(limit, most) if isinstance(limit, int) else limit, offset=offset,
                include_geometry=include_geometry is True, most=most,
            ),
        )

    @plugin_function_logger("GeospatialPlugin", log_content=False)
    @kernel_function(
        description=(
            "Count the features of an uploaded map file and total their area and length, for the whole file or for those "
            "that pass a filter. With only document_id it also describes the file: its layers, and each property with "
            "its kind, range or values. group_by is a property name, to get the same numbers for each of its values. "
            + _FILTER_HELP +
            " Totals are of whole features, including parts outside the place asked about. Quote the totals as returned."
        )
    )
    def summarize_features(self, document_id: str, group_by: str = "", filter_json: str = "") -> dict:
        return self._file_answer(
            "summarize_features", document_id,
            lambda store, read, _most: summarize_features(store, group_by, filter_json, read),
        )

    @plugin_function_logger("GeospatialPlugin", log_content=False)
    @kernel_function(
        description=(
            "The features of an uploaded map file closest to a point, nearest first, each with its distance over the "
            "ground. point_json is a [longitude, latitude] position. A feature that holds the point is at distance 0. "
            "filter_json can limit the search by layer and properties, as in find_features, but takes no place."
        )
    )
    def nearest_features(
        self, document_id: str, point_json: str, limit: int = 5, filter_json: str = "", include_geometry: bool = False,
    ) -> dict:
        return self._file_answer(
            "nearest_features", document_id,
            lambda store, read, most: nearest_features(
                store, read(point_json, "point_json"), filter_json, read,
                limit=min(limit, most) if isinstance(limit, int) else limit,
                include_geometry=include_geometry is True, most=most,
            ),
        )

    @plugin_function_logger("GeospatialPlugin", log_content=False)
    @kernel_function(
        description=(
            "The values an uploaded GeoTIFF holds at places, such as the elevation at a point. document_id is the file's "
            "document id. locations_json is one [longitude, latitude] position or a list of up to 50, in WGS 84. Returns "
            "each band's value at each place, null where the file has no data there. Units are only known when the file "
            "or a band name states them."
        )
    )
    def raster_values(self, document_id: str, locations_json: str) -> dict:
        return self._answer(
            "raster_values",
            lambda _read: raster_values(document_id, get_current_user_id(), _positions(locations_json)),
        )

    @plugin_function_logger("GeospatialPlugin", log_content=False)
    @kernel_function(
        description=(
            "Statistics of one band of an uploaded GeoTIFF over an area: lowest, highest, mean and median value, spread, and "
            "how much of the area has data. For a file of classes, such as land cover, it returns the share of each class "
            "number. area_json is a GeoJSON polygon in WGS 84; leave it empty for the whole file. Large areas are sampled, "
            "and the note says so: pass it on."
            + _REFERENCE_HELP
        )
    )
    def raster_statistics(self, document_id: str, area_json: str = "", band: int = 1) -> dict:
        def compute(read):
            area = None if area_json in (None, "", "{}") else read(area_json, "area_json")
            if area is not None and area.geom_type not in ("Polygon", "MultiPolygon"):
                raise GeospatialInputError("area_json must be a polygon.")
            if isinstance(band, bool) or not isinstance(band, int):
                raise GeospatialInputError("band must be a band number.")
            return raster_statistics(document_id, get_current_user_id(), area, band)

        return self._answer("raster_statistics", compute)

    @plugin_function_logger("GeospatialPlugin", log_content=False)
    @kernel_function(
        description=(
            "Save points, lines and areas as a GeoJSON file the person can download, for example computed buffers or "
            "sites with their measurements. features_json is a GeoJSON FeatureCollection or a list of up to 2,000 "
            "Features in WGS 84 with [longitude, latitude] positions; put what is known about each in its properties. "
            "file_name is a short name. Call it once for each file wanted, with every feature in that call. The file "
            "is listed with the answer. Do not repeat its contents. To draw the file on a map, colored by one of its "
            "properties, give the file_id this returns to an Azure Maps action."
        )
    )
    def create_geojson_file(self, features_json: str, file_name: str = "") -> dict:
        def save(_read):
            # Loaded with the call: the shared map functions bring the storage modules with them.
            from functions_shared_map_action import invocation_context

            collection = feature_collection(features_json, "features_json")
            count = len(collection["features"])
            user_id, conversation_id, _display_name = invocation_context()
            card = save_action_file(
                self, "create_geojson_file", file_name=action_file_name(file_name, GEOJSON_FORMAT, "features"),
                content=json.dumps(collection, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
                file_format=GEOJSON_FORMAT, user_id=user_id, conversation_id=conversation_id,
                summary=f"{count:,} {'feature' if count == 1 else 'features'}, WGS 84",
            )
            return {
                "file_name": card["file_name"], "file_id": card["artifact_message_id"], "feature_count": count,
                GENERATED_FILE_KEY: card,
            }

        return self._answer("create_geojson_file", save)
