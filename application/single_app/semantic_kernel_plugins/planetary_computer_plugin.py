# planetary_computer_plugin.py
"""
Planetary Computer action: find Earth-observation imagery and describe it.

The catalogs, the request rules and the render presets are in ``functions_planetary_computer``. Each
function here checks what it was asked for, makes at most a few bounded requests and returns the
catalog's own facts. No address, token or tiler parameter is in a result.
"""

import logging
from typing import Any, Dict, List, Optional

from semantic_kernel.functions import kernel_function

from functions_appinsights import log_event
from functions_call_outcomes import failed_result, not_found_result
from functions_map_layer_builder import LAYERS_OFF_MESSAGE, build_layer, layer_reference
from functions_planetary_computer import (
    MAX_COLLECTIONS_LISTED,
    PLANETARY_COMPUTER_SCENES_RENDER_TYPE,
    CatalogClient,
    CatalogError,
    build_search_body,
    list_presets,
    parse_limit,
    require_id,
)
from functions_settings import get_settings
from planetary_computer_settings import (
    PLANETARY_COMPUTER_DISPLAY_NAME,
    PLANETARY_COMPUTER_PLUGIN_TYPE,
    SWITCHED_OFF_MESSAGE,
    is_map_raster_layers_enabled,
    is_planetary_computer_enabled,
    normalize_allowed_collections,
    normalize_allowed_presets,
    normalize_scene_limit,
)
from semantic_kernel_plugins.base_plugin import BasePlugin
from semantic_kernel_plugins.plugin_invocation_logger import plugin_function_logger


MAP_LAYER_FUNCTION_NAME = "prepare_map_layer"
FUNCTION_NAMES = (
    "list_collections", "describe_collection", "search_scenes", "describe_scene", MAP_LAYER_FUNCTION_NAME,
)


class PlanetaryComputerPlugin(BasePlugin):
    READ_ONLY_FUNCTIONS = frozenset(FUNCTION_NAMES)

    def __init__(self, manifest: Optional[Dict[str, Any]] = None):
        super().__init__(manifest)
        self.manifest = manifest or {}

    def get_functions(self) -> List[str]:
        """The functions offered now. A layer can be prepared only while maps can show one."""
        layers_on = is_map_raster_layers_enabled(get_settings())
        return [name for name in FUNCTION_NAMES if layers_on or name != MAP_LAYER_FUNCTION_NAME]

    @property
    def display_name(self) -> str:
        return PLANETARY_COMPUTER_DISPLAY_NAME

    @property
    def metadata(self) -> Dict[str, Any]:
        return {
            "name": self.manifest.get("name", PLANETARY_COMPUTER_PLUGIN_TYPE),
            "type": PLANETARY_COMPUTER_PLUGIN_TYPE,
            "description": (
                "Search satellite imagery, elevation, land cover and other Earth-observation data by place and date, "
                "and describe what was found. Reads Microsoft's public Planetary Computer data catalog or an "
                "organization's own GeoCatalog."
            ),
            "methods": [
                {
                    "name": name,
                    "description": str(getattr(getattr(self, name), "__kernel_function_description__", "") or ""),
                    "parameters": [],
                    "returns": {"type": "dict", "description": "Facts from the catalog."},
                }
                for name in self.get_functions()
            ],
        }

    def _fields(self) -> Dict[str, Any]:
        fields = self.manifest.get("additionalFields")
        return fields if isinstance(fields, dict) else {}

    def _allowed_collections(self) -> List[str]:
        return normalize_allowed_collections(self._fields().get("allowed_collections"))

    def _permitted_collection(self, collection_id: Any) -> str:
        checked = require_id(collection_id, "collection_id")
        allowed = self._allowed_collections()
        if allowed and checked not in allowed:
            raise ValueError(f"This action reads only these collections: {', '.join(allowed)}.")
        return checked

    def _answer(self, operation: str, read: Any) -> Dict[str, Any]:
        """Run one read and state what it came to. ``read`` takes the settings and the client."""
        try:
            settings = get_settings()
            if not is_planetary_computer_enabled(settings):
                return failed_result({"success": False, "error": SWITCHED_OFF_MESSAGE, "error_type": "turned_off"})
            return {
                "success": True,
                **read(settings, CatalogClient(self.manifest)),
                "source_action_name": str(self.manifest.get("name") or PLANETARY_COMPUTER_PLUGIN_TYPE),
            }
        except ValueError as exc:
            return failed_result({"success": False, "error": str(exc), "error_type": "validation"})
        except CatalogError as exc:
            if exc.error_type == "not_found":
                return not_found_result(exc.message, operation=operation)
            return failed_result({"success": False, "error": exc.message, "error_type": exc.error_type})
        except Exception as exc:
            log_event(
                "[PLANETARY_COMPUTER] A catalog function failed unexpectedly",
                extra={"operation": operation, "error_type": type(exc).__name__},
                level=logging.ERROR,
            )
            return failed_result({
                "success": False, "error": "The catalog request failed unexpectedly.", "error_type": "unexpected",
            })

    @plugin_function_logger("PlanetaryComputerPlugin")
    @kernel_function(
        description=(
            "List the collections in the imagery catalog: satellite imagery, elevation, land cover and more. "
            "query filters by keyword, such as 'sentinel', 'elevation' or 'land cover'; leave it empty to list them "
            "all. Returns each collection's id, title, description, time span, extent and licence. An end of null "
            "means the collection is still being added to."
        )
    )
    def list_collections(self, query: str = "") -> dict:
        def read(_settings, client):
            allowed = self._allowed_collections()
            words = str(query or "").lower().split()[:10]
            matches = []
            for collection in client.collections():
                if allowed and collection["id"] not in allowed:
                    continue
                named = f"{collection['id']} {collection.get('title', '')}".lower()
                described = f"{' '.join(collection.get('keywords', []))} {collection.get('description', '')}".lower()
                if all(word in named or word in described for word in words):
                    # A collection named by the words comes before one that only mentions them.
                    matches.append((not all(word in named for word in words), len(matches), collection))
            matches.sort(key=lambda match: match[:2])
            shown = [
                {name: value for name, value in collection.items() if name != "keywords"}
                for _mentioned, _position, collection in matches[:MAX_COLLECTIONS_LISTED]
            ]
            return {
                "collections": shown,
                "match_count": len(matches),
                "more_available": len(matches) > len(shown),
            }

        return self._answer("list_collections", read)

    @plugin_function_logger("PlanetaryComputerPlugin")
    @kernel_function(
        description=(
            "Describe one collection before searching it: its bands or assets with resolution in metres, time span, "
            "licence, the fields a search can filter on, and the render presets it offers with what each one shows "
            "and its legend. Use a collection id returned by list_collections."
        )
    )
    def describe_collection(self, collection_id: str) -> dict:
        def read(_settings, client):
            checked = self._permitted_collection(collection_id)
            collection = client.collection(checked)
            result = {"collection": collection}
            try:
                published = client.published_views(checked)
            except CatalogError as exc:
                published = []
                if exc.error_type != "not_found":
                    result["note"] = "The collection's own published views could not be read just now."
            result["render_presets"] = list_presets(
                client.source, checked, published, normalize_allowed_presets(self._fields().get("allowed_presets")),
            )
            return result

        return self._answer("describe_collection", read)

    @plugin_function_logger("PlanetaryComputerPlugin", log_content=False)
    @kernel_function(
        description=(
            "Search one collection for scenes over an area and period. The chat shows the scenes as a list. "
            "area_json is a [west, south, east, north] box or a GeoJSON Point, Polygon or MultiPolygon geometry, in "
            "WGS 84 longitude and latitude. start and end are ISO 8601; a date with no time means the whole day in "
            "UTC, and either may be left out. max_cloud_cover is a percentage from 0 to 100, for optical imagery "
            "only: leave it out for radar, elevation or land cover. filters_json is a JSON object of property to "
            "{operator: value}, with the operators eq, lt, lte, gt, gte and in, on the fields describe_collection "
            "lists. sort is newest, oldest or least_cloud. Returns up to limit scenes (10 unless asked, 50 at most) "
            "and more_available when the catalog has more. Never guess an item id: use the ids this returns. Report "
            "dates and cloud cover as returned."
        )
    )
    def search_scenes(
        self,
        collection_id: str,
        area_json: str,
        start: str = "",
        end: str = "",
        max_cloud_cover: str = "",
        filters_json: str = "",
        limit: str = "",
        sort: str = "newest",
    ) -> dict:
        def read(settings, client):
            checked = self._permitted_collection(collection_id)
            maximum = min(
                normalize_scene_limit(self._fields().get("max_scenes_per_search")),
                normalize_scene_limit(settings.get("planetary_computer_max_scenes_per_search")),
            )
            body = build_search_body(
                checked, area_json, start, end, max_cloud_cover, filters_json, parse_limit(limit, maximum), sort,
            )
            # A search of a collection that does not exist finds nothing, which would read as "no imagery".
            collection = client.collection(checked)
            scenes, more = client.search(body, checked)
            return {
                "render_type": PLANETARY_COMPUTER_SCENES_RENDER_TYPE,
                "collection_id": checked,
                "collection_title": collection.get("title") or checked,
                "licence": collection.get("licence"),
                "providers": collection.get("providers", []),
                "scene_count": len(scenes),
                "scenes": scenes,
                "more_available": more,
            }

        return self._answer("search_scenes", read)

    @plugin_function_logger("PlanetaryComputerPlugin")
    @kernel_function(
        description=(
            "Describe one scene in full: its properties, footprint geometry, and assets with type, resolution and "
            "bands. Search first, then use a collection_id and item_id that search_scenes returned; never guess an "
            "item id. It returns facts about the scene, not pixel values: do not estimate those."
        )
    )
    def describe_scene(self, collection_id: str, item_id: str) -> dict:
        def read(_settings, client):
            checked = self._permitted_collection(collection_id)
            return {"scene": client.scene(checked, require_id(item_id, "item_id"))}

        return self._answer("describe_scene", read)

    @plugin_function_logger("PlanetaryComputerPlugin")
    @kernel_function(
        description=(
            "Prepare imagery to draw on a map, as one layer. This does not change a map: pass the layer it returns, "
            "unchanged, as layer_json to add_map_layer for a shared map, or in the layers_json array of "
            "create_map_visualization for a map in the reply. item_ids_json is a JSON array of 1 to 10 item ids that "
            "search_scenes returned, all from collection_id; several make one mosaic with the first on top, for an "
            "area that no single scene covers. render is a preset that describe_collection lists. title is optional. "
            "Two scenes to compare are two layers."
        )
    )
    def prepare_map_layer(self, collection_id: str, item_ids_json: str, render: str, title: str = "") -> dict:
        def read(settings, client):
            if not is_map_raster_layers_enabled(settings):
                raise ValueError(LAYERS_OFF_MESSAGE)
            layer, preset = build_layer(self.manifest, collection_id, item_ids_json, render, title, client=client)
            return {
                "layer": layer_reference(self.manifest, layer),
                "shows": preset["meaning"],
                **{name: layer[name] for name in ("acquired_at", "acquired_from", "acquired_to") if name in layer},
                "bounds": layer["bounds"],
                "legend": layer["legend"],
                "on_a_map": False,
            }

        return self._answer("prepare_map_layer", read)
