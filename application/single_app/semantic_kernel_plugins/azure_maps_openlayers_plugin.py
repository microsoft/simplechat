# azure_maps_openlayers_plugin.py
"""Semantic Kernel plugin for Azure Maps visualizations rendered with OpenLayers.

One action type, two map sources. With ``azure_maps`` the action calls Azure Maps with its own key, or
SimpleChat's managed identity, and draws one self-contained map per message (``create_map_visualization``). With ``shared_map_server`` it
keeps one persistent map per piece of work on SimpleChat's shared map server and exposes the shared map
functions instead (functions_shared_map_action.py). With either source, an action can also turn on
location lookups: places, addresses, nearby places, routes, reachable areas and time zones
(functions_azure_maps_lookup_action.py).
"""

import json
import logging
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

from semantic_kernel.functions import kernel_function
from semantic_kernel.functions.kernel_plugin import KernelPlugin

from functions_appinsights import log_event
from functions_call_outcomes import failed_result
from functions_azure_maps import (
    AZURE_MAPS_DEFAULT_TILESET_ID,
    AZURE_MAPS_DEFAULT_LANGUAGE,
    AZURE_MAPS_DEFAULT_VIEW,
    AZURE_MAPS_PLUGIN_DISPLAY_NAME,
    AZURE_MAPS_PLUGIN_TYPE,
    AZURE_MAPS_RENDER_TYPE,
    AZURE_MAPS_SOURCE_SHARED_SERVER,
    AZURE_MAPS_TILE_ATTRIBUTION,
    build_tile_proxy_url_template,
    create_tile_proxy_token,
    get_azure_maps_sign_in,
    get_azure_maps_source,
)
from functions_azure_maps_lookup_action import AzureMapsLookupFunctions
from functions_map_data_layers import build_document_layer
from functions_map_layer_builder import layers_from_references
from functions_map_layer_tokens import create_layer_tile_token
from functions_planetary_computer import CatalogError
from functions_settings import get_settings
from functions_shared_map_action import MAP_EXPORT_FORMATS, SharedMapActionFunctions, invocation_context, shared_map_functions
from map_layer_contract import LAYER_KIND_NAMES, RASTER_KIND
from semantic_kernel_plugins.base_plugin import BasePlugin
from semantic_kernel_plugins.plugin_invocation_logger import plugin_function_logger


MARKER_IMAGE_URL_MAX_LENGTH = 2048
MARKER_IMAGE_CAPTION_MAX_LENGTH = 200
MARKER_FIELD_LIMIT = 12
MARKER_FIELD_LABEL_MAX_LENGTH = 60
MARKER_FIELD_VALUE_MAX_LENGTH = 300
UNSAFE_URL_CHARACTERS = re.compile(r"[\s\"'<>\\]")


DIRECT_FUNCTION_NAMES = ("create_map_visualization",)
MAX_INLINE_LAYERS = 8
DATA_LAYER_FILES = frozenset({"document_id", "file_id"})
DATA_LAYER_PARTS = frozenset({*DATA_LAYER_FILES, "layer", "title", "style", "label_property"})


class AzureMapsOpenLayersPlugin(SharedMapActionFunctions, AzureMapsLookupFunctions, BasePlugin):
    # A map is drawn in the reply from the places given, and a lookup only reads. The other
    # functions change the conversation's shared map, which is saved.
    READ_ONLY_FUNCTIONS = frozenset({
        "create_map_visualization", "get_map_summary", "show_map", "compare_map_layers",
        "find_place", "describe_location", "search_nearby", "get_route", "get_reachable_area", "get_timezone",
    })
    PUBLISHED_FILE_FORMATS = {"export_map": MAP_EXPORT_FORMATS}

    @classmethod
    def file_formats_for(cls, manifest: Dict[str, Any]) -> Dict[str, Any]:
        """Only a map on the shared map server can be exported."""
        shared = get_azure_maps_source(manifest) == AZURE_MAPS_SOURCE_SHARED_SERVER
        return cls.PUBLISHED_FILE_FORMATS if shared else {}

    def __init__(self, manifest: Optional[Dict[str, Any]] = None):
        super().__init__(manifest)
        self.manifest = manifest or {}
        self.map_source = get_azure_maps_source(self.manifest)

    @property
    def uses_shared_map_server(self) -> bool:
        return self.map_source == AZURE_MAPS_SOURCE_SHARED_SERVER

    def get_functions(self) -> List[str]:
        """Only the chosen map source's functions and the lookups the action turned on reach the model."""
        source_functions = shared_map_functions() if self.uses_shared_map_server else DIRECT_FUNCTION_NAMES
        return [*source_functions, *self.enabled_lookup_functions()]

    def get_kernel_plugin(self, plugin_name: str = AZURE_MAPS_PLUGIN_TYPE) -> KernelPlugin:
        functions = {
            function_name: getattr(self, function_name)
            for function_name in self.get_functions()
            if hasattr(getattr(self, function_name, None), "__kernel_function__")
        }
        return KernelPlugin.from_object(plugin_name, functions, description=self.metadata.get("description"))

    @property
    def display_name(self) -> str:
        return AZURE_MAPS_PLUGIN_DISPLAY_NAME

    @property
    def metadata(self) -> Dict[str, Any]:
        metadata = self._map_source_metadata()
        lookups = self.enabled_lookup_functions()
        if lookups:
            metadata["description"] += (
                " Look up places, addresses, routes or areas with this action's lookup functions first, and map the "
                "coordinates they return."
            )
            metadata["methods"].extend(
                {
                    "name": function_name,
                    "description": str(getattr(getattr(self, function_name), "__kernel_function_description__", "") or ""),
                    "parameters": [],
                    "returns": {"type": "dict", "description": "What Azure Maps found, ready to map."},
                }
                for function_name in lookups
            )
        return metadata

    def _map_source_metadata(self) -> Dict[str, Any]:
        if self.uses_shared_map_server:
            return {
                "name": self.manifest.get("name", AZURE_MAPS_PLUGIN_TYPE),
                "type": AZURE_MAPS_PLUGIN_TYPE,
                "description": (
                    "Build one persistent map per piece of work on SimpleChat's shared map server. Agents add places, "
                    "routes and areas in phases over a conversation, and people follow one live map."
                ),
                "methods": [
                    {
                        "name": function_name,
                        "description": str(getattr(getattr(self, function_name), "__kernel_function_description__", "") or ""),
                        "parameters": [],
                        "returns": {"type": "dict", "description": "The change, or what the map holds."},
                    }
                    for function_name in shared_map_functions()
                ],
            }
        return {
            "name": self.manifest.get("name", AZURE_MAPS_PLUGIN_TYPE),
            "type": AZURE_MAPS_PLUGIN_TYPE,
            "description": (
                "Prepare structured Azure Maps visualizations that the chat UI renders inline with OpenLayers. "
                "Use this when you already know the locations or polygon coordinates to show on an interactive map."
            ),
            "methods": [
                {
                    "name": "create_map_visualization",
                    "description": "Create an interactive Azure Maps visualization for chat. Supply location markers plus optional path and polygon overlays as JSON using longitude/latitude coordinates.",
                    "parameters": [
                        {
                            "name": "title",
                            "type": "str",
                            "description": "Short title displayed above the map card.",
                            "required": True,
                        },
                        {
                            "name": "summary",
                            "type": "str",
                            "description": "Optional one or two sentence summary shown above the map.",
                            "required": False,
                        },
                        {
                            "name": "locations_json",
                            "type": "str",
                            "description": (
                                "JSON array of point objects. Each item should include longitude and latitude, plus optional label, "
                                "description, color, icon_name, image_url (an https link to a photo of the place, shown with the marker), "
                                "image_caption, and fields (a list of {label, value} pairs such as a reading's time or a transponder ID)."
                            ),
                            "required": False,
                        },
                        {
                            "name": "areas_json",
                            "type": "str",
                            "description": "JSON array of polygon area objects. Each item should include coordinates as longitude/latitude pairs, plus optional label, description, stroke_color, and fill_color.",
                            "required": False,
                        },
                        {
                            "name": "paths_json",
                            "type": "str",
                            "description": "JSON array of path objects. Each item should include ordered coordinates as longitude/latitude pairs, plus optional label, description, stroke_color, and line_width.",
                            "required": False,
                        },
                        {
                            "name": "view_json",
                            "type": "str",
                            "description": "Optional JSON object with preferred center, zoom, max_zoom, and fit_to_features settings.",
                            "required": False,
                        },
                        {
                            "name": "tileset_id",
                            "type": "str",
                            "description": "Optional Azure Maps raster tileset ID such as microsoft.base.road or microsoft.imagery.",
                            "required": False,
                        },
                        {
                            "name": "layers_json",
                            "type": "str",
                            "description": (
                                "JSON array of imagery layers to draw under the features, from the bottom one up. Each is the "
                                "layer that an imagery action's prepare_map_layer returned, unchanged."
                            ),
                            "required": False,
                        },
                        {
                            "name": "compare_json",
                            "type": "str",
                            "description": (
                                "Optional JSON object that opens the map comparing two of the layers in layers_json, such as "
                                "{\"left\": 1, \"right\": 2}. Each number is a layer's place in that list, from 1."
                            ),
                            "required": False,
                        },
                        {
                            "name": "data_layers_json",
                            "type": "str",
                            "description": (
                                "JSON array of uploaded map files to draw as they are, each an object with document_id and "
                                "any of layer, title, label_property and style."
                            ),
                            "required": False,
                        },
                    ],
                    "returns": {
                        "type": "dict",
                        "description": "Structured visualization payload with a secure tile proxy URL template for inline chat rendering.",
                    },
                }
            ],
        }

    def _parse_json(self, raw_value: Any, field_name: str, expected_type: type, default_value: Any) -> Any:
        if raw_value in (None, ""):
            return default_value

        if isinstance(raw_value, expected_type):
            return raw_value

        try:
            parsed_value = json.loads(str(raw_value))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{field_name} must be valid JSON.") from exc

        if not isinstance(parsed_value, expected_type):
            raise ValueError(f"{field_name} must decode to {expected_type.__name__}.")

        return parsed_value

    def _coerce_float(self, value: Any, field_name: str) -> float:
        try:
            return float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{field_name} must be a valid number.") from exc

    def _normalize_label(self, raw_label: Any, fallback_label: str) -> str:
        normalized_label = str(raw_label or "").strip()
        return normalized_label or fallback_label

    def _normalize_marker(self, marker: Dict[str, Any], index: int) -> Dict[str, Any]:
        latitude = marker.get("latitude", marker.get("lat"))
        longitude = marker.get("longitude", marker.get("lon", marker.get("lng")))
        if latitude is None or longitude is None:
            raise ValueError(f"locations_json[{index}] must include latitude and longitude.")

        normalized_marker = {
            "id": str(marker.get("id") or f"marker-{index + 1}"),
            "label": self._normalize_label(
                marker.get("label") or marker.get("title") or marker.get("name"),
                f"Location {index + 1}",
            ),
            "description": str(
                marker.get("description") or marker.get("popup") or marker.get("details") or ""
            ).strip(),
            "latitude": self._coerce_float(latitude, f"locations_json[{index}].latitude"),
            "longitude": self._coerce_float(longitude, f"locations_json[{index}].longitude"),
            "color": str(marker.get("color") or "#0d6efd").strip() or "#0d6efd",
            "icon_name": str(marker.get("icon_name") or marker.get("icon") or "").strip(),
        }
        image_url, image_caption = self._normalize_marker_image(marker)
        if image_url:
            normalized_marker["image_url"] = image_url
            if image_caption:
                normalized_marker["image_caption"] = image_caption
        fields = self._normalize_fields(marker.get("fields"))
        if fields:
            normalized_marker["fields"] = fields
        return normalized_marker

    def _raw_marker_image(self, marker: Dict[str, Any]) -> Tuple[Any, Any]:
        raw_image = marker.get("image")
        image_object = raw_image if isinstance(raw_image, dict) else {}
        raw_url = (
            marker.get("image_url")
            or marker.get("imageUrl")
            or image_object.get("url")
            or (raw_image if isinstance(raw_image, str) else "")
        )
        raw_caption = (
            marker.get("image_caption")
            or marker.get("imageCaption")
            or image_object.get("caption")
            or image_object.get("label")
            or ""
        )
        return raw_url, raw_caption

    def _normalize_image_url(self, raw_value: Any) -> str:
        """An https link the chat can load as an image, or an empty string."""
        candidate = str(raw_value or "").strip()
        if not candidate or len(candidate) > MARKER_IMAGE_URL_MAX_LENGTH or UNSAFE_URL_CHARACTERS.search(candidate):
            return ""
        try:
            parsed_url = urlparse(candidate)
            host = parsed_url.hostname
        except ValueError:
            return ""
        if parsed_url.scheme.lower() != "https" or not host:
            return ""
        return candidate

    def _normalize_marker_image(self, marker: Dict[str, Any]) -> Tuple[str, str]:
        raw_url, raw_caption = self._raw_marker_image(marker)
        image_url = self._normalize_image_url(raw_url)
        if not image_url:
            return "", ""
        return image_url, str(raw_caption).strip()[:MARKER_IMAGE_CAPTION_MAX_LENGTH]

    def _normalize_fields(self, raw_fields: Any) -> List[Dict[str, str]]:
        if isinstance(raw_fields, dict):
            pairs = list(raw_fields.items())
        elif isinstance(raw_fields, list):
            pairs = [
                (item.get("label") or item.get("name"), item.get("value"))
                for item in raw_fields
                if isinstance(item, dict)
            ]
        else:
            return []

        fields: List[Dict[str, str]] = []
        for raw_label, raw_value in pairs:
            if isinstance(raw_value, bool):
                raw_value = "Yes" if raw_value else "No"
            if not isinstance(raw_value, (str, int, float)):
                continue
            label = str(raw_label or "").strip()[:MARKER_FIELD_LABEL_MAX_LENGTH]
            value = str(raw_value).strip()[:MARKER_FIELD_VALUE_MAX_LENGTH]
            if label and value:
                fields.append({"label": label, "value": value})
            if len(fields) == MARKER_FIELD_LIMIT:
                break
        return fields

    def _normalize_area_ring(self, coordinates: Any, index: int) -> List[List[float]]:
        if not isinstance(coordinates, list) or not coordinates:
            raise ValueError(f"areas_json[{index}].coordinates must be a JSON array of longitude/latitude pairs.")

        first_item = coordinates[0]
        if isinstance(first_item, list) and first_item and isinstance(first_item[0], list):
            coordinates = first_item

        normalized_ring: List[List[float]] = []
        for point_index, point in enumerate(coordinates):
            if not isinstance(point, Sequence) or len(point) < 2:
                raise ValueError(
                    f"areas_json[{index}].coordinates[{point_index}] must contain longitude and latitude."
                )
            normalized_ring.append([
                self._coerce_float(point[0], f"areas_json[{index}].coordinates[{point_index}].longitude"),
                self._coerce_float(point[1], f"areas_json[{index}].coordinates[{point_index}].latitude"),
            ])

        if len(normalized_ring) < 3:
            raise ValueError(f"areas_json[{index}] must contain at least three coordinate pairs.")

        if normalized_ring[0] != normalized_ring[-1]:
            normalized_ring.append(list(normalized_ring[0]))

        return normalized_ring

    def _normalize_area(self, area: Dict[str, Any], index: int) -> Dict[str, Any]:
        return {
            "id": str(area.get("id") or f"area-{index + 1}"),
            "label": self._normalize_label(
                area.get("label") or area.get("title") or area.get("name"),
                f"Area {index + 1}",
            ),
            "description": str(
                area.get("description") or area.get("popup") or area.get("details") or ""
            ).strip(),
            "coordinates": self._normalize_area_ring(area.get("coordinates"), index),
            "stroke_color": str(area.get("stroke_color") or area.get("strokeColor") or "#b02a37").strip() or "#b02a37",
            "fill_color": str(area.get("fill_color") or area.get("fillColor") or "rgba(176, 42, 55, 0.20)").strip() or "rgba(176, 42, 55, 0.20)",
        }

    def _normalize_path_coordinates(self, coordinates: Any, index: int) -> List[List[float]]:
        if not isinstance(coordinates, list) or not coordinates:
            raise ValueError(f"paths_json[{index}].coordinates must be a JSON array of longitude/latitude pairs.")

        if isinstance(coordinates[0], list) and coordinates[0] and isinstance(coordinates[0][0], list):
            coordinates = coordinates[0]

        normalized_path: List[List[float]] = []
        for point_index, point in enumerate(coordinates):
            if not isinstance(point, Sequence) or len(point) < 2:
                raise ValueError(
                    f"paths_json[{index}].coordinates[{point_index}] must contain longitude and latitude."
                )
            normalized_path.append([
                self._coerce_float(point[0], f"paths_json[{index}].coordinates[{point_index}].longitude"),
                self._coerce_float(point[1], f"paths_json[{index}].coordinates[{point_index}].latitude"),
            ])

        if len(normalized_path) < 2:
            raise ValueError(f"paths_json[{index}] must contain at least two coordinate pairs.")

        return normalized_path

    def _normalize_path(self, path: Dict[str, Any], index: int) -> Dict[str, Any]:
        raw_line_width = path.get("line_width", path.get("lineWidth", path.get("width", 4)))
        line_width = int(self._coerce_float(raw_line_width, f"paths_json[{index}].line_width"))
        return {
            "id": str(path.get("id") or f"path-{index + 1}"),
            "label": self._normalize_label(
                path.get("label") or path.get("title") or path.get("name"),
                f"Path {index + 1}",
            ),
            "description": str(
                path.get("description") or path.get("popup") or path.get("details") or ""
            ).strip(),
            "coordinates": self._normalize_path_coordinates(path.get("coordinates"), index),
            "stroke_color": str(path.get("stroke_color") or path.get("strokeColor") or "#0b5ed7").strip() or "#0b5ed7",
            "line_width": max(1, min(12, line_width)),
        }

    def _collect_reference_points(
        self,
        markers: List[Dict[str, Any]],
        areas: List[Dict[str, Any]],
        paths: List[Dict[str, Any]],
        layers: Sequence[Dict[str, Any]] = (),
    ) -> List[Tuple[float, float]]:
        points = [
            (marker["longitude"], marker["latitude"])
            for marker in markers
        ]

        for area in areas:
            for longitude, latitude in area.get("coordinates", []):
                points.append((float(longitude), float(latitude)))

        for path in paths:
            for longitude, latitude in path.get("coordinates", []):
                points.append((float(longitude), float(latitude)))

        if not points:
            # A map with layers and no features of its own opens on the layers.
            for layer in layers:
                west, south, east, north = layer["bounds"]
                points.extend([(west, south), (east, north)])

        return points

    def _normalize_view(
        self,
        raw_view: Dict[str, Any],
        markers: List[Dict[str, Any]],
        areas: List[Dict[str, Any]],
        paths: List[Dict[str, Any]],
        layers: Sequence[Dict[str, Any]] = (),
    ) -> Dict[str, Any]:
        reference_points = self._collect_reference_points(markers, areas, paths, layers)
        provided_center = raw_view.get("center")

        if isinstance(provided_center, Sequence) and len(provided_center) >= 2:
            center = [
                self._coerce_float(provided_center[0], "view_json.center[0]"),
                self._coerce_float(provided_center[1], "view_json.center[1]"),
            ]
        elif reference_points:
            avg_longitude = sum(point[0] for point in reference_points) / len(reference_points)
            avg_latitude = sum(point[1] for point in reference_points) / len(reference_points)
            center = [round(avg_longitude, 6), round(avg_latitude, 6)]
        else:
            center = [0.0, 20.0]

        raw_zoom = raw_view.get("zoom")
        if raw_zoom in (None, ""):
            zoom = 14 if len(markers) == 1 and not areas and not paths else 10
            if layers and not markers and not areas and not paths:
                zoom = max(layers[0].get("min_zoom", 0), 8)
        else:
            zoom = int(self._coerce_float(raw_zoom, "view_json.zoom"))

        raw_max_zoom = raw_view.get("max_zoom", raw_view.get("maxZoom"))
        if raw_max_zoom in (None, ""):
            max_zoom = 15
        else:
            max_zoom = int(self._coerce_float(raw_max_zoom, "view_json.max_zoom"))

        fit_to_features = raw_view.get("fit_to_features", raw_view.get("fitToFeatures", True))

        return {
            "center": center,
            "zoom": max(1, min(22, zoom)),
            "max_zoom": max(1, min(22, max_zoom)),
            "fit_to_features": bool(fit_to_features),
        }

    def _normalize_tileset_id(self, tileset_id: str) -> str:
        normalized_tileset_id = str(tileset_id or AZURE_MAPS_DEFAULT_TILESET_ID).strip()
        if not normalized_tileset_id:
            return AZURE_MAPS_DEFAULT_TILESET_ID
        if not re.fullmatch(r"[A-Za-z0-9._-]+", normalized_tileset_id):
            raise ValueError("tileset_id contains unsupported characters.")
        return normalized_tileset_id

    def _map_layers(self, layers_json: Any, data_layers_json: Any) -> List[Dict[str, Any]]:
        """The map's imagery with its data layers above, each with a token that loads it for the person asking."""
        settings = get_settings()
        user_id, conversation_id, _display_name = invocation_context()
        layers = layers_from_references(user_id, layers_json, settings, maximum=MAX_INLINE_LAYERS)
        wanted = self._parse_json(data_layers_json, "data_layers_json", list, [])
        if len(wanted) > MAX_INLINE_LAYERS:
            raise ValueError(f"A map holds up to {MAX_INLINE_LAYERS} data layers.")
        for item in wanted:
            if not isinstance(item, dict) or not any(item.get(name) for name in DATA_LAYER_FILES) or set(item) - DATA_LAYER_PARTS:
                raise ValueError(
                    "Each of data_layers_json must be an object with document_id or file_id, and any of "
                    f"{', '.join(sorted(DATA_LAYER_PARTS - DATA_LAYER_FILES))}."
                )
            order = len(layers) + 1
            layer = build_document_layer(user_id, settings=settings, conversation_id=conversation_id, **{"document_id": "", **item})
            layers.append({**layer, "id": f"L-{order:04d}", "order": order})
        return [{**layer, "tile_token": create_layer_tile_token(layer, user_id)} for layer in layers]

    def _compared_layers(self, compare_json: Any, layers: List[Dict[str, Any]]) -> Dict[str, Any]:
        """The ids of the two layers a map opens comparing, from their places in the list, or nothing."""
        wanted = self._parse_json(compare_json, "compare_json", dict, {})
        if not wanted:
            return {}
        places = [wanted.get("left"), wanted.get("right")]
        usable = set(wanted) == {"left", "right"} and all(
            isinstance(place, int) and not isinstance(place, bool) and 1 <= place <= len(layers) for place in places
        )
        if not usable or places[0] == places[1]:
            raise ValueError(
                "compare_json must name two different layers by their place in layers_json, such as {\"left\": 1, \"right\": 2}."
            )
        return {"compare": {"left": layers[places[0] - 1]["id"], "right": layers[places[1] - 1]["id"]}}

    @plugin_function_logger("AzureMapsOpenLayersPlugin")
    @kernel_function(
        description=(
            "Create an inline Azure Maps visualization for chat using OpenLayers. "
            "Provide locations_json as a JSON array with longitude and latitude for each point, "
            "and optionally provide polygon areas_json or ordered paths_json using longitude/latitude coordinate pairs. "
            "A point can also carry image_url (an https link to a photo of the place), image_caption, and fields, "
            "a list of {label, value} pairs such as a reading's time or a transponder ID, which the chat shows with the marker. "
            "layers_json draws imagery under the features: a JSON array of layers that an imagery action's "
            "prepare_map_layer returned, unchanged, from the bottom one up. An uploaded GeoTIFF is {\"document_id\": "
            "\"...\"}, with optional bands (one band number, or three for red, green and blue), render (natural, grey, "
            "viridis, magma or terrain) and title. "
            "compare_json, such as {\"left\": 1, \"right\": 2}, "
            "opens the map with a divider between two of the layers in layers_json, the earlier one on the left. "
            "data_layers_json draws every feature of uploaded map files, straight from the file, with a legend: a JSON "
            "array of up to 8 objects with document_id, or the file_id of a GeoJSON file that create_geojson_file saved in this "
            "conversation, and any of layer (needed only when the file has several), title, "
            "label_property and style. style is an object with any of color (#rrggbb), fill_opacity, line_width and "
            "color_by. color_by is a property's name, or an object with property, type (categories or range), categories "
            "(up to 12 values, or {value, color}), ramp (yellow_red, blue, viridis or purple_green), min, max, unit and "
            "other_color. Use this instead of copying a file's features into the other lists."
        )
    )
    def create_map_visualization(
        self,
        title: str,
        summary: str = "",
        locations_json: str = "[]",
        areas_json: str = "[]",
        paths_json: str = "[]",
        view_json: str = "{}",
        tileset_id: str = AZURE_MAPS_DEFAULT_TILESET_ID,
        layers_json: str = "[]",
        data_layers_json: str = "[]",
        compare_json: str = "{}",
    ) -> dict:
        try:
            sign_in = get_azure_maps_sign_in(self.manifest)

            raw_locations = self._parse_json(locations_json, "locations_json", list, [])
            raw_areas = self._parse_json(areas_json, "areas_json", list, [])
            raw_paths = self._parse_json(paths_json, "paths_json", list, [])
            raw_view = self._parse_json(view_json, "view_json", dict, {})

            markers = [self._normalize_marker(marker, index) for index, marker in enumerate(raw_locations)]
            areas = [self._normalize_area(area, index) for index, area in enumerate(raw_areas)]
            paths = [self._normalize_path(path, index) for index, path in enumerate(raw_paths)]
            layers = self._map_layers(layers_json, data_layers_json)
            compared = self._compared_layers(compare_json, [layer for layer in layers if layer["kind"] == RASTER_KIND])
            if not markers and not areas and not paths and not layers:
                raise ValueError("Provide at least one marker in locations_json, one path in paths_json, one polygon in areas_json, or one layer in layers_json or data_layers_json.")

            normalized_title = str(title or "").strip() or "Interactive Map"
            normalized_summary = str(summary or "").strip()
            normalized_tileset_id = self._normalize_tileset_id(tileset_id)
            view = self._normalize_view(raw_view, markers, areas, paths, layers)
            tile_proxy_token = create_tile_proxy_token(sign_in)

            map_payload = {
                "title": normalized_title,
                "summary": normalized_summary,
                "map_provider": "azure_maps",
                "map_library": "openlayers",
                "tileset_id": normalized_tileset_id,
                "tile_url_template": build_tile_proxy_url_template(
                    tile_proxy_token,
                    tileset_id=normalized_tileset_id,
                    language=AZURE_MAPS_DEFAULT_LANGUAGE,
                    view=AZURE_MAPS_DEFAULT_VIEW,
                    tile_size=256,
                ),
                "tile_attribution": AZURE_MAPS_TILE_ATTRIBUTION,
                "view": view,
                "markers": markers,
                "paths": paths,
                "areas": areas,
                "source_action_name": str(self.manifest.get("name") or AZURE_MAPS_PLUGIN_TYPE),
                **({"layers": layers} if layers else {}),
                **compared,
            }

            marker_count = len(markers)
            path_count = len(paths)
            area_count = len(areas)
            feature_counts = []
            if marker_count:
                feature_counts.append(f"{marker_count} marker{'s' if marker_count != 1 else ''}")
            if path_count:
                feature_counts.append(f"{path_count} path{'s' if path_count != 1 else ''}")
            if area_count:
                feature_counts.append(f"{area_count} area{'s' if area_count != 1 else ''}")
            for kind, name in LAYER_KIND_NAMES.items():
                count = sum(layer["kind"] == kind for layer in layers)
                if count:
                    feature_counts.append(f"{count} {name}{'s' if count != 1 else ''}")
            feature_summary = ', '.join(feature_counts) if feature_counts else '0 features'
            summary_text = f"Prepared an interactive Azure Maps view with {feature_summary}."
            ignored_images = sum(
                1
                for raw_marker, marker in zip(raw_locations, markers)
                if self._raw_marker_image(raw_marker)[0] and "image_url" not in marker
            )
            if ignored_images:
                summary_text += (
                    f" Left out {ignored_images} image link{'s' if ignored_images != 1 else ''} "
                    f"that {'were' if ignored_images != 1 else 'was'} not an https URL."
                )
            return {
                "success": True,
                "render_type": AZURE_MAPS_RENDER_TYPE,
                "summary": summary_text,
                "map_payload": map_payload,
            }
        except ValueError as exc:
            return failed_result({
                "success": False,
                "error": str(exc),
                "error_type": "validation",
            })
        except CatalogError as exc:
            return failed_result({"success": False, "error": exc.message, "error_type": exc.error_type})
        except Exception as exc:
            log_event(
                f"[AZURE_MAPS_PLUGIN] Failed to build Azure Maps visualization: {exc}",
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return failed_result({
                "success": False,
                "error": "Failed to build Azure Maps visualization.",
                "error_type": "unexpected",
                "details": str(exc),
            })