# geospatial_plugin.py
"""
Geospatial action: distances, areas, buffers and overlaps computed in code, and shapes saved as a file.

The arithmetic is in ``functions_geospatial_operations``. Each calculation reads its arguments, runs and
returns numbers that name their unit and method. ``create_geojson_file`` saves features as a GeoJSON
file in the conversation (functions_action_files). Nothing is sent anywhere.
"""

import json
import logging
from typing import Any, Dict, List, Optional

from semantic_kernel.functions import kernel_function

from functions_action_files import ActionFileError, action_file_name, save_action_file
from functions_appinsights import log_event
from functions_call_outcomes import failed_result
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
from functions_published_files import GENERATED_FILE_KEY, GEOJSON_FORMAT, published_file_formats
from functions_settings import get_settings
from geospatial_settings import (
    GEOSPATIAL_DISPLAY_NAME,
    GEOSPATIAL_PLUGIN_TYPE,
    GEOSPATIAL_SWITCHED_OFF_MESSAGE,
    is_geospatial_enabled,
    normalize_vertex_limit,
)
from semantic_kernel_plugins.base_plugin import BasePlugin
from semantic_kernel_plugins.plugin_invocation_logger import plugin_function_logger


CALCULATION_NAMES = (
    "measure_distance", "measure_geometry", "buffer_geometry", "relate_geometries", "convert_coordinates",
)
FUNCTION_NAMES = (*CALCULATION_NAMES, "create_geojson_file")


class GeospatialPlugin(BasePlugin):
    READ_ONLY_FUNCTIONS = frozenset(CALCULATION_NAMES)
    PUBLISHED_FILE_FORMATS = published_file_formats("create_geojson_file")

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
                "Compute distances, areas, buffers and overlaps of points, lines and areas on the ground, and convert "
                "coordinates between systems. Every number names its unit and method. Use it instead of working out "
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

            def read(value: Any, name: str, repair: bool = False):
                parsed = parse_geometry(value, name, max_vertices=max_vertices, repair=repair is True)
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

    @plugin_function_logger("GeospatialPlugin", log_content=False)
    @kernel_function(
        description=(
            "Save points, lines and areas as a GeoJSON file the person can download, for example computed buffers or "
            "sites with their measurements. features_json is a GeoJSON FeatureCollection or a list of up to 2,000 "
            "Features in WGS 84 with [longitude, latitude] positions; put what is known about each in its properties. "
            "file_name is a short name. Call it once for each file wanted, with every feature in that call. The file "
            "is listed with the answer: do not write a link to it, and do not repeat its contents."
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
            return {"file_name": card["file_name"], "feature_count": count, GENERATED_FILE_KEY: card}

        return self._answer("create_geojson_file", save)
