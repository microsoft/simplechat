# functions_azure_maps_lookup_action.py
"""The Azure Maps action's lookup functions, for both of its map sources.

Mixed into the action's plugin class. Each function checks what the agent asked for, counts the lookup
against the person's and the conversation's limits, sends it through the action's map source and
returns results the map functions accept unchanged (functions_azure_maps_services.py).

The functions exist for an action only when an admin allows lookups and the action turns their group on.
They are logged without their content: an address someone looks up stays in the conversation.
"""

import logging
from typing import Any, Callable, Dict, Optional, Tuple

from semantic_kernel.functions import kernel_function

from functions_appinsights import log_event
from functions_azure_maps import (
    AZURE_MAPS_DEFAULT_ENDPOINT,
    AZURE_MAPS_SOURCE_SHARED_SERVER,
    build_azure_maps_auth_headers,
    get_azure_maps_source,
    get_lookup_function_names,
)
from functions_azure_maps_lookup_limits import build_lookup_limiter
from functions_azure_maps_services import (
    OPERATION_GEOCODE,
    OPERATION_REACHABLE_AREA,
    OPERATION_REVERSE_GEOCODE,
    OPERATION_ROUTE,
    OPERATION_SEARCH,
    OPERATION_TIMEZONE,
    DirectLookupTransport,
    LocationLookupError,
    MapServerLookupTransport,
    normalize_address,
    normalize_nearby,
    normalize_places,
    normalize_reachable_area,
    normalize_route,
    normalize_timezone,
    prepare_geocode,
    prepare_reachable_area,
    prepare_reverse_geocode,
    prepare_route,
    prepare_search,
    prepare_timezone,
    run_lookup,
)
from functions_call_outcomes import failed_result
from functions_settings import get_settings
from functions_shared_map_action import invocation_context
from functions_shared_maps import MapServerClient, SharedMapError, require_shared_map_server_config
from semantic_kernel_plugins.plugin_invocation_logger import plugin_function_logger


def lookups_allowed(settings: Optional[Dict[str, Any]]) -> bool:
    return (settings or {}).get("enable_azure_maps_lookups") is True


class AzureMapsLookupFunctions:
    """Kernel functions that look places up. ``manifest`` is the action's saved configuration."""

    def enabled_lookup_functions(self) -> Tuple[str, ...]:
        """The lookup functions this action offers now. None unless an admin allows lookups."""
        names = get_lookup_function_names(self.manifest)
        return names if names and lookups_allowed(get_settings()) else ()

    def _lookup_transport(self) -> Any:
        if get_azure_maps_source(self.manifest) == AZURE_MAPS_SOURCE_SHARED_SERVER:
            return MapServerLookupTransport(MapServerClient(require_shared_map_server_config()))
        endpoint = str((self.manifest or {}).get("endpoint") or AZURE_MAPS_DEFAULT_ENDPOINT)
        try:
            headers = build_azure_maps_auth_headers(self.manifest)
        except ValueError as exc:
            raise LocationLookupError("lookup_auth_failed", str(exc)) from exc
        return DirectLookupTransport(endpoint, headers)

    def _lookup(
        self,
        function_name: str,
        operation: str,
        prepare: Callable[[], Tuple[Dict[str, Any], Callable[[Dict[str, Any]], Dict[str, Any]]]],
    ) -> Dict[str, Any]:
        """Run one lookup. ``prepare`` checks the input and returns the request and its normalizer."""
        try:
            settings = get_settings()
            if function_name not in get_lookup_function_names(self.manifest) or not lookups_allowed(settings):
                raise LocationLookupError("lookup_turned_off", "This location lookup isn't turned on for this action.")
            body, normalize = prepare()
            transport = self._lookup_transport()
            user_id, conversation_id, _display_name = invocation_context()
            # Counted last, so a lookup that can't be sent uses up nothing.
            build_lookup_limiter(settings).count_lookup(user_id, conversation_id)
            return {"success": True, **run_lookup(transport, operation, body, normalize)}
        except LocationLookupError as exc:
            result: Dict[str, Any] = {"success": False, "error": exc.message, "error_type": exc.code}
            if exc.retry_after_seconds:
                result["retry_after_seconds"] = exc.retry_after_seconds
            return failed_result(result)
        except SharedMapError as exc:
            return failed_result({"success": False, "error": exc.message, "error_type": exc.code})
        except Exception as exc:
            # The exception's text can repeat the query, so only its type is logged.
            log_event(
                "[AZURE_MAPS_LOOKUP] A location lookup failed unexpectedly.",
                extra={"operation": operation, "error_type": type(exc).__name__},
                level=logging.ERROR,
            )
            return failed_result({
                "success": False, "error": "The location lookup couldn't be completed.", "error_type": "unexpected",
            })

    @plugin_function_logger("AzureMapsOpenLayersPlugin", log_content=False)
    @kernel_function(
        description=(
            "Look up a place name or address and get its coordinates from Azure Maps. Use this before mapping whenever "
            "the person gave a name or address: never use coordinates from memory, and use the returned ones exactly. "
            "Each match is ready to pass to the map as a location. When resolution is 'ambiguous', show the person the "
            "matches and ask which one they mean; do not choose for them. near_json, an object with longitude and "
            "latitude, prefers places close to a point. country is a two-letter code that keeps matches in one country."
        )
    )
    def find_place(self, query: str, near_json: str = "", country: str = "", limit: int = 0) -> dict:
        def prepare():
            body, options = prepare_geocode(query, near_json, country, limit)
            return body, lambda answer: normalize_places(answer, options)

        return self._lookup("find_place", OPERATION_GEOCODE, prepare)

    @plugin_function_logger("AzureMapsOpenLayersPlugin", log_content=False)
    @kernel_function(
        description=(
            "Turn coordinates into the nearest address or area, using Azure Maps. The place returned has the address's "
            "own coordinates, which can differ slightly from the point asked about."
        )
    )
    def describe_location(self, longitude: float, latitude: float) -> dict:
        return self._lookup(
            "describe_location", OPERATION_REVERSE_GEOCODE,
            lambda: (prepare_reverse_geocode(longitude, latitude), normalize_address),
        )

    @plugin_function_logger("AzureMapsOpenLayersPlugin", log_content=False)
    @kernel_function(
        description=(
            "Find places of a kind near a point, such as 'hospital' or 'fuel station', using Azure Maps. center_json is "
            "an object with longitude and latitude; get it from find_place when the person named a place. Results are "
            "nearest first with distance_m, and each is ready to pass to the map as a location. radius_m can be up to "
            "50000 and limit up to 25. When more_available is true, say the list is not complete."
        )
    )
    def search_nearby(self, category_or_query: str, center_json: str, radius_m: int = 0, limit: int = 0) -> dict:
        return self._lookup(
            "search_nearby", OPERATION_SEARCH,
            lambda: (prepare_search(category_or_query, center_json, radius_m, limit), normalize_nearby),
        )

    @plugin_function_logger("AzureMapsOpenLayersPlugin", log_content=False)
    @kernel_function(
        description=(
            "Get a route between 2 to 25 stops from Azure Maps, with distance, duration and each leg. stops_json is a "
            "JSON array of objects with longitude, latitude and label, in travel order; look places up with find_place "
            "first. mode is driving, truck or walking; cycling is not available. depart_at is a date and time with a "
            "UTC offset. avoid_json is a JSON array of highways, tolls, ferries, tunnels, border_crossings, "
            "low_emission_zones or unpaved_roads. To draw it, pass path unchanged as an item of paths_json, and stops as "
            "locations_json. Never draw a route from memory."
        )
    )
    def get_route(
        self, stops_json: str, mode: str = "driving", depart_at: str = "", avoid_json: str = "", max_points: int = 0,
    ) -> dict:
        def prepare():
            body, options = prepare_route(stops_json, mode, depart_at, avoid_json, max_points)
            return body, lambda answer: normalize_route(answer, body, options)

        return self._lookup("get_route", OPERATION_ROUTE, prepare)

    @plugin_function_logger("AzureMapsOpenLayersPlugin", log_content=False)
    @kernel_function(
        description=(
            "Get the area that can be reached from a point within a travel time or distance, from Azure Maps. "
            "center_json is an object with longitude and latitude. Give either minutes, up to 120, or meters, up to "
            "200000. mode is driving or truck; walking is not available. To draw it, pass area unchanged as an item of "
            "areas_json."
        )
    )
    def get_reachable_area(self, center_json: str, minutes: float = 0, meters: float = 0, mode: str = "driving") -> dict:
        def prepare():
            body = prepare_reachable_area(center_json, minutes, meters, mode)
            return body, lambda answer: normalize_reachable_area(answer, body)

        return self._lookup("get_reachable_area", OPERATION_REACHABLE_AREA, prepare)

    @plugin_function_logger("AzureMapsOpenLayersPlugin", log_content=False)
    @kernel_function(
        description=(
            "Get the time zone, UTC offset and local time at a point, from Azure Maps. at is a date and time with a UTC "
            "offset; leave it empty for now. Use it to turn field times at a place into another time zone."
        )
    )
    def get_timezone(self, longitude: float, latitude: float, at: str = "") -> dict:
        return self._lookup(
            "get_timezone", OPERATION_TIMEZONE, lambda: (prepare_timezone(longitude, latitude, at), normalize_timezone),
        )
