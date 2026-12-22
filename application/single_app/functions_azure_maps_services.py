# functions_azure_maps_services.py
"""Azure Maps lookups: places, addresses, nearby places, routes, reachable areas and time zones.

A lookup has three parts. ``prepare_*`` checks what the agent asked for and returns a small typed
request. A transport sends it and returns Azure Maps' own JSON. ``normalize_*`` turns that into
results the map functions already accept, so "find, then map" needs no reformatting: a place is a
``locations_json`` item, a route's ``path`` a ``paths_json`` item and an ``area`` an ``areas_json`` item.

There are two transports, one per map source. ``DirectLookupTransport`` calls Azure Maps with the
action's own sign-in. ``MapServerLookupTransport`` posts the same typed request to the shared map
server, which calls Azure Maps with its identity (``mapserver/lookups.py``). Both return the same
JSON, so results are normalized once, here.

Every call is billable, and what a person looks up can be personal. Nothing here logs a query, an
address, a coordinate or Azure Maps' reply: only the operation, status, duration and result count.
Automatic dependency tracking is off for the calls too, because it records the whole URL.
"""

import heapq
import json
import logging
import math
import re
import time
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import requests
from opentelemetry.instrumentation.utils import suppress_instrumentation

from functions_appinsights import log_event
from functions_azure_maps import (
    AZURE_MAPS_DEFAULT_ENDPOINT,
    AZURE_MAPS_GEOCODE_API_VERSION,
    AZURE_MAPS_ROUTE_API_VERSION,
    AZURE_MAPS_SEARCH_API_VERSION,
    AZURE_MAPS_SOURCE_DIRECT,
    AZURE_MAPS_SOURCE_SHARED_SERVER,
    AZURE_MAPS_TIMEZONE_API_VERSION,
)
from functions_outbound_destinations import OutboundDestinationError
from functions_outbound_http import guarded_probe_request


OPERATION_GEOCODE = "geocode"
OPERATION_REVERSE_GEOCODE = "reverse-geocode"
OPERATION_SEARCH = "search"
OPERATION_ROUTE = "route"
OPERATION_REACHABLE_AREA = "reachable-area"
OPERATION_TIMEZONE = "timezone"

QUERY_MAX_LENGTH = 300
DEFAULT_PLACE_MATCHES = 5
MAX_PLACE_MATCHES = 10
# Azure Maps returns at most 20 matches. A country filter reads all of them before it caps.
SERVICE_MAX_PLACE_MATCHES = 20
DEFAULT_NEARBY_PLACES = 10
MAX_NEARBY_PLACES = 25
DEFAULT_NEARBY_RADIUS_M = 5000
MAX_NEARBY_RADIUS_M = 50000
MIN_ROUTE_STOPS = 2
MAX_ROUTE_STOPS = 25
DEFAULT_ROUTE_POINTS = 500
# The shared map takes up to 2,000 points in one path or area.
MAX_ROUTE_POINTS = 2000
MAX_REACHABLE_MINUTES = 120
MAX_REACHABLE_METERS = 200000

ROUTE_MODES = ("driving", "truck", "walking")
REACHABLE_MODES = ("driving", "truck")
# What an agent may write for each thing to avoid, and Azure Maps' own name for it.
ROUTE_AVOID_OPTIONS = {
    "highways": "limitedAccessHighways",
    "tolls": "tollRoads",
    "ferries": "ferries",
    "tunnels": "tunnels",
    "border_crossings": "borderCrossings",
    "low_emission_zones": "lowEmissionZones",
    "unpaved_roads": "unpavedRoads",
}

LOOKUP_TIMEOUT_SECONDS = 20
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
GEO_JSON_CONTENT_TYPE = "application/geo+json"

RESOLUTION_SINGLE = "single"
RESOLUTION_AMBIGUOUS = "ambiguous"
RESOLUTION_NONE = "none"


class LocationLookupError(Exception):
    """A lookup that couldn't be answered. ``message`` is safe to show and never repeats the query."""

    def __init__(self, code: str, message: str, *, retry_after_seconds: Optional[int] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_after_seconds = retry_after_seconds


def _invalid(message: str) -> LocationLookupError:
    return LocationLookupError("invalid_request", message)


def _unreadable() -> LocationLookupError:
    return LocationLookupError("lookup_unavailable", "Azure Maps sent an answer that couldn't be read. Try again.")


# --- Checking what was asked for ------------------------------------------------------------------


def _number(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise _invalid(f"{name} must be a number.")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise _invalid(f"{name} must be a number.") from exc
    if not math.isfinite(number):
        raise _invalid(f"{name} must be a number.")
    return number


def _coordinates(longitude: Any, latitude: Any, name: str = "") -> Tuple[float, float]:
    prefix = f"{name} " if name else ""
    lon = _number(longitude, f"{prefix}longitude")
    lat = _number(latitude, f"{prefix}latitude")
    if not -180 <= lon <= 180:
        raise _invalid(f"{prefix}longitude must be between -180 and 180.")
    if not -90 <= lat <= 90:
        raise _invalid(f"{prefix}latitude must be between -90 and 90. Coordinates are longitude first.")
    return lon, lat


def _parse_json(value: Any, name: str) -> Any:
    if not isinstance(value, str):
        return value
    if not value.strip():
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError as exc:
        raise _invalid(f"{name} must be valid JSON.") from exc


def _point(value: Any, name: str) -> Tuple[float, float, str]:
    """A point given as ``{longitude, latitude, label}`` or ``[longitude, latitude]``."""
    if isinstance(value, dict):
        longitude = value.get("longitude", value.get("lon", value.get("lng")))
        latitude = value.get("latitude", value.get("lat"))
        label = str(value.get("label") or value.get("name") or "").strip()
    elif isinstance(value, (list, tuple)) and len(value) == 2:
        longitude, latitude, label = value[0], value[1], ""
    else:
        raise _invalid(f"{name} must be an object with longitude and latitude, or a [longitude, latitude] pair.")
    lon, lat = _coordinates(longitude, latitude, name)
    return lon, lat, label


def _bounded_int(value: Any, name: str, default: int, maximum: int) -> int:
    """A whole number from 1 to ``maximum``. Nothing or zero means the default; more is capped."""
    if value in (None, "", 0):
        return default
    number = int(_number(value, name))
    if number < 1:
        raise _invalid(f"{name} must be at least 1.")
    return min(number, maximum)


def _query(value: Any, name: str) -> str:
    text = " ".join(str(value or "").split())
    if not text:
        raise _invalid(f"{name} is required.")
    if len(text) > QUERY_MAX_LENGTH:
        raise _invalid(f"{name} can be up to {QUERY_MAX_LENGTH} characters.")
    return text


def _moment(value: Any, name: str) -> str:
    """A date and time with its UTC offset, as ISO 8601, or an empty string when none is given."""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise _invalid(f"{name} must be a date and time such as 2027-03-01T09:00:00-05:00.") from exc
    if moment.tzinfo is None:
        raise _invalid(f"{name} needs a UTC offset, such as 2027-03-01T09:00:00-05:00. get_timezone gives a place's offset.")
    return moment.replace(microsecond=0).isoformat()


def _mode(value: Any, allowed: Sequence[str], what: str) -> str:
    mode = str(value or "").strip().lower() or allowed[0]
    if mode not in allowed:
        raise LocationLookupError(
            "mode_not_supported",
            f"Azure Maps doesn't offer that mode for {what}. It offers {', '.join(allowed[:-1])} and {allowed[-1]}.",
        )
    return mode


def prepare_geocode(query: Any, near_json: Any = "", country: Any = "", limit: Any = 0) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """The geocoding request, and how its matches are filtered and capped afterwards."""
    country_code = str(country or "").strip().upper()
    if country_code and not re.fullmatch(r"[A-Z]{2}", country_code):
        raise _invalid("country must be a two-letter ISO country code such as US.")
    matches = _bounded_int(limit, "limit", DEFAULT_PLACE_MATCHES, MAX_PLACE_MATCHES)
    body: Dict[str, Any] = {
        "query": _query(query, "query"),
        # One more than asked for shows whether there are others.
        "limit": SERVICE_MAX_PLACE_MATCHES if country_code else matches + 1,
    }
    near = _parse_json(near_json, "near_json")
    if near:
        body["longitude"], body["latitude"], _label = _point(near, "near_json")
    return body, {"country": country_code, "limit": matches}


def prepare_reverse_geocode(longitude: Any, latitude: Any) -> Dict[str, Any]:
    lon, lat = _coordinates(longitude, latitude)
    return {"longitude": lon, "latitude": lat}


def prepare_search(category_or_query: Any, center_json: Any, radius_m: Any = 0, limit: Any = 0) -> Dict[str, Any]:
    center = _parse_json(center_json, "center_json")
    if not center:
        raise _invalid("center_json is required: an object with longitude and latitude.")
    lon, lat, _label = _point(center, "center_json")
    return {
        "query": _query(category_or_query, "category_or_query"),
        "longitude": lon,
        "latitude": lat,
        "radius_m": _bounded_int(radius_m, "radius_m", DEFAULT_NEARBY_RADIUS_M, MAX_NEARBY_RADIUS_M),
        "limit": _bounded_int(limit, "limit", DEFAULT_NEARBY_PLACES, MAX_NEARBY_PLACES),
    }


def prepare_route(
    stops_json: Any, mode: Any = "driving", depart_at: Any = "", avoid_json: Any = "", max_points: Any = 0,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """The route request, and what the answer needs from the ask: stop labels and the point cap."""
    stops = _parse_json(stops_json, "stops_json")
    if not isinstance(stops, list) or not MIN_ROUTE_STOPS <= len(stops) <= MAX_ROUTE_STOPS:
        raise _invalid(f"stops_json must be a JSON array of {MIN_ROUTE_STOPS} to {MAX_ROUTE_STOPS} stops in travel order.")
    points = [_point(stop, f"stops_json[{index}]") for index, stop in enumerate(stops)]
    route_mode = _mode(mode, ROUTE_MODES, "routes")
    requested = _parse_json(avoid_json, "avoid_json") or []
    if not isinstance(requested, list):
        raise _invalid("avoid_json must be a JSON array.")
    avoid: List[str] = []
    for item in requested:
        name = str(item or "").strip()
        service_name = ROUTE_AVOID_OPTIONS.get(name.lower()) or (name if name in ROUTE_AVOID_OPTIONS.values() else "")
        if not service_name:
            raise _invalid(f"avoid_json can hold: {', '.join(ROUTE_AVOID_OPTIONS)}.")
        if service_name not in avoid:
            avoid.append(service_name)
    if avoid and route_mode == "walking":
        raise _invalid("avoid_json applies to driving and truck routes only.")
    body: Dict[str, Any] = {"stops": [[lon, lat] for lon, lat, _label in points], "mode": route_mode, "avoid": avoid}
    departure = _moment(depart_at, "depart_at")
    if departure:
        body["depart_at"] = departure
    return body, {
        "stops": points,
        "max_points": max(2, _bounded_int(max_points, "max_points", DEFAULT_ROUTE_POINTS, MAX_ROUTE_POINTS)),
    }


def prepare_reachable_area(center_json: Any, minutes: Any = 0, meters: Any = 0, mode: Any = "driving") -> Dict[str, Any]:
    center = _parse_json(center_json, "center_json")
    if not center:
        raise _invalid("center_json is required: an object with longitude and latitude.")
    lon, lat, _label = _point(center, "center_json")
    time_budget = _number(minutes or 0, "minutes")
    distance_budget = _number(meters or 0, "meters")
    if time_budget < 0 or distance_budget < 0 or bool(time_budget) == bool(distance_budget):
        raise _invalid("Give either minutes or meters, more than zero, and not both.")
    # A smaller area than the one asked for would be wrong, so this limit refuses instead of capping.
    if time_budget > MAX_REACHABLE_MINUTES or distance_budget > MAX_REACHABLE_METERS:
        raise _invalid(f"The reachable area can cover up to {MAX_REACHABLE_MINUTES} minutes or {MAX_REACHABLE_METERS} meters.")
    body: Dict[str, Any] = {"longitude": lon, "latitude": lat, "mode": _mode(mode, REACHABLE_MODES, "reachable areas")}
    if time_budget:
        body["seconds"] = max(1, round(time_budget * 60))
    else:
        body["meters"] = max(1, round(distance_budget))
    return body


def prepare_timezone(longitude: Any, latitude: Any, at: Any = "") -> Dict[str, Any]:
    body = prepare_reverse_geocode(longitude, latitude)
    moment = _moment(at, "at")
    if moment:
        body["at"] = moment
    return body


# --- Sending it -----------------------------------------------------------------------------------


def _pair(body: Dict[str, Any], *names: str) -> str:
    return ",".join(str(float(body[name])) for name in names)


def build_azure_maps_request(operation: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """The Azure Maps call for a typed request: ``method``, ``path``, ``params`` and ``json``.

    The map server builds the same calls in ``mapserver/lookups.py``; a functional test keeps the two equal.
    """
    if operation == OPERATION_GEOCODE:
        params: Dict[str, Any] = {
            "api-version": AZURE_MAPS_GEOCODE_API_VERSION, "query": body["query"], "top": body["limit"],
        }
        if body.get("longitude") is not None:
            params["coordinates"] = _pair(body, "longitude", "latitude")
        return {"method": "GET", "path": "/geocode", "params": params, "json": None}
    if operation == OPERATION_REVERSE_GEOCODE:
        params = {"api-version": AZURE_MAPS_GEOCODE_API_VERSION, "coordinates": _pair(body, "longitude", "latitude")}
        return {"method": "GET", "path": "/reverseGeocode", "params": params, "json": None}
    if operation == OPERATION_SEARCH:
        params = {
            "api-version": AZURE_MAPS_SEARCH_API_VERSION,
            "query": body["query"],
            "lat": body["latitude"],
            "lon": body["longitude"],
            "radius": body["radius_m"],
            "limit": body["limit"],
            "idxSet": "POI",
        }
        return {"method": "GET", "path": "/search/fuzzy/json", "params": params, "json": None}
    if operation == OPERATION_ROUTE:
        payload: Dict[str, Any] = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": list(stop)},
                    "properties": {"pointIndex": index, "pointType": "waypoint"},
                }
                for index, stop in enumerate(body["stops"])
            ],
            "travelMode": body["mode"],
            # Azure Maps returns the line only when it is asked for.
            "routeOutputOptions": ["routePath"],
        }
        if body.get("avoid"):
            payload["avoid"] = list(body["avoid"])
        if body.get("depart_at"):
            payload["departAt"] = body["depart_at"]
        params = {"api-version": AZURE_MAPS_ROUTE_API_VERSION}
        return {"method": "POST", "path": "/route/directions", "params": params, "json": payload}
    if operation == OPERATION_REACHABLE_AREA:
        properties: Dict[str, Any] = {"travelMode": body["mode"]}
        if body.get("seconds"):
            properties["timeBudgetInSec"] = body["seconds"]
        else:
            properties["distanceBudgetInMeters"] = body["meters"]
        payload = {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [body["longitude"], body["latitude"]]},
            "properties": properties,
        }
        params = {"api-version": AZURE_MAPS_ROUTE_API_VERSION}
        return {"method": "POST", "path": "/route/range", "params": params, "json": payload}
    if operation == OPERATION_TIMEZONE:
        # This API takes latitude first.
        params = {"api-version": AZURE_MAPS_TIMEZONE_API_VERSION, "query": _pair(body, "latitude", "longitude")}
        if body.get("at"):
            params["timeStamp"] = body["at"]
        return {"method": "GET", "path": "/timezone/byCoordinates/json", "params": params, "json": None}
    raise ValueError(f"Unknown lookup operation: {operation}")


class DirectLookupTransport:
    """Calls Azure Maps with the action's own sign-in, under the outbound destination policy."""

    map_source = AZURE_MAPS_SOURCE_DIRECT

    def __init__(self, endpoint: str, auth_headers: Dict[str, str], *, send: Optional[Callable[..., Any]] = None):
        self._endpoint = str(endpoint or AZURE_MAPS_DEFAULT_ENDPOINT).strip().rstrip("/")
        self._auth_headers = auth_headers
        self._send = send or guarded_probe_request

    def __call__(self, operation: str, body: Dict[str, Any]) -> Dict[str, Any]:
        call = build_azure_maps_request(operation, body)
        headers = {"Accept": "application/json", **self._auth_headers}
        options: Dict[str, Any] = {"params": call["params"], "timeout": LOOKUP_TIMEOUT_SECONDS}
        if call["json"] is not None:
            headers["Content-Type"] = GEO_JSON_CONTENT_TYPE
            options["data"] = json.dumps(call["json"]).encode("utf-8")
        try:
            with suppress_instrumentation():
                response = self._send(
                    call["method"], f"{self._endpoint}{call['path']}", max_bytes=MAX_RESPONSE_BYTES, headers=headers, **options,
                )
        except OutboundDestinationError as exc:
            raise LocationLookupError(
                "destination_blocked", "The outbound policy refused the Azure Maps address or its answer.",
            ) from exc
        except requests.RequestException as exc:
            raise LocationLookupError("lookup_unavailable", "Azure Maps couldn't be reached. Try again.") from exc
        status = int(response.status_code)
        if status in (401, 403):
            raise LocationLookupError(
                "lookup_auth_failed", "Azure Maps refused this action's sign-in. An admin can check it with Test connection.",
            )
        if status == 429:
            raise LocationLookupError("lookup_rate_limited", "Azure Maps is limiting requests right now. Wait and try again.")
        if status in (400, 404):
            raise _not_answered(operation)
        if status != 200:
            raise LocationLookupError("lookup_unavailable", "Azure Maps couldn't complete the lookup. Try again.")
        try:
            answer = response.json()
        except ValueError as exc:
            raise _unreadable() from exc
        if not isinstance(answer, dict):
            raise _unreadable()
        return answer


def _not_answered(operation: str) -> LocationLookupError:
    if operation == OPERATION_ROUTE:
        return LocationLookupError("no_route", "Azure Maps found no route between those stops for this mode and time.")
    if operation == OPERATION_REACHABLE_AREA:
        return LocationLookupError("no_area", "Azure Maps found no reachable area from that point.")
    return LocationLookupError("lookup_not_answered", "Azure Maps couldn't answer that lookup as asked.")


class MapServerLookupTransport:
    """Sends the typed request to the shared map server, which calls Azure Maps with its own identity.

    ``client`` is a ``MapServerClient``. Its errors are read by their ``status`` and ``code``.
    """

    map_source = AZURE_MAPS_SOURCE_SHARED_SERVER

    def __init__(self, client: Any):
        self._client = client

    def __call__(self, operation: str, body: Dict[str, Any]) -> Dict[str, Any]:
        try:
            answer = self._client.lookup(operation, body)
        except Exception as exc:
            code, status = getattr(exc, "code", None), getattr(exc, "status", None)
            if code is None or status is None:
                raise
            raise self._translated(operation, code, status, str(getattr(exc, "message", ""))) from exc
        if not isinstance(answer, dict):
            raise _unreadable()
        return answer

    @staticmethod
    def _translated(operation: str, code: str, status: int, message: str) -> LocationLookupError:
        if code == "lookups_unavailable":
            return LocationLookupError(
                "location_lookup_not_configured",
                "Location lookup isn't configured: the shared map server runs without an Azure Maps account.",
            )
        if code == "lookup_not_answered":
            return _not_answered(operation)
        if code == "lookup_rate_limited":
            return LocationLookupError(code, "Azure Maps is limiting requests right now. Wait and try again.")
        if status == 404:
            # A map server from before the lookup endpoints has no such route.
            return LocationLookupError(
                "location_lookup_needs_update", "The shared map server is an earlier version without location lookup. An admin can update it.",
            )
        if status in (400, 413):
            return _invalid("The shared map server refused the lookup as asked.")
        return LocationLookupError("lookup_unavailable", message or "The shared map server couldn't complete the lookup.")


def run_lookup(transport: Any, operation: str, body: Dict[str, Any], normalize: Callable[[Dict[str, Any]], Dict[str, Any]]) -> Dict[str, Any]:
    """Send one lookup and normalize its answer, logging what happened but never what was asked or found."""
    started = time.monotonic()
    status, count = "ok", 0
    try:
        result = normalize(transport(operation, body))
        count = int(result.get("result_count") or 0)
        return result
    except LocationLookupError as exc:
        status = exc.code
        raise
    except Exception:
        status = "unexpected"
        raise
    finally:
        log_event(
            "[AZURE_MAPS_LOOKUP] Lookup finished.",
            extra={
                "operation": operation,
                "map_source": transport.map_source,
                "status": status,
                "duration_ms": round((time.monotonic() - started) * 1000),
                "result_count": count,
            },
            level=logging.INFO if status == "ok" else logging.WARNING,
        )


# --- Reading the answer ---------------------------------------------------------------------------


def _dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _answer_point(value: Any) -> Optional[Tuple[float, float]]:
    """A ``[longitude, latitude]`` pair from the service, or None when it isn't one."""
    if not isinstance(value, (list, tuple)) or len(value) < 2:
        return None
    try:
        return _coordinates(value[0], value[1])
    except LocationLookupError:
        return None


def _place(longitude: float, latitude: float, label: str, address: str, system: str, record_id: str = "") -> Dict[str, Any]:
    lon, lat = round(longitude, 6), round(latitude, 6)
    return {
        "label": label or address or "Unnamed place",
        "description": address,
        "longitude": lon,
        "latitude": lat,
        "source": {"system": system, "record_id": (record_id or f"{lon},{lat}")[:120]},
    }


def _geocoded_place(feature: Any) -> Optional[Dict[str, Any]]:
    properties = _dict(_dict(feature).get("properties"))
    point = _answer_point(_dict(_dict(feature).get("geometry")).get("coordinates"))
    if point is None:
        return None
    address = _dict(properties.get("address"))
    country = _dict(address.get("countryRegion"))
    formatted = _text(address.get("formattedAddress"))
    match_codes = [code for code in _list(properties.get("matchCodes")) if isinstance(code, str)]
    place = _place(
        point[0], point[1], _text(address.get("addressLine")) or formatted, formatted, "azure_maps_geocoding",
    )
    place.update({
        "match_type": _text(properties.get("type")),
        "confidence": _text(properties.get("confidence")),
        "match_codes": match_codes,
        "country_code": _text(country.get("ISO")).upper(),
    })
    if "UpHierarchy" in match_codes:
        place["match_note"] = "A broader area than the one asked for."
    return place


def _resolution(matches: List[Dict[str, Any]]) -> str:
    """Whether the service settled on one place. Read only from its own confidence and match codes."""
    if not matches:
        return RESOLUTION_NONE
    if len(matches) == 1:
        return RESOLUTION_AMBIGUOUS if "Ambiguous" in matches[0]["match_codes"] else RESOLUTION_SINGLE
    strong = [match for match in matches if match["confidence"] == "High"]
    if len(strong) == 1 and "Good" in strong[0]["match_codes"] and "Ambiguous" not in strong[0]["match_codes"]:
        return RESOLUTION_SINGLE
    return RESOLUTION_AMBIGUOUS


def normalize_places(answer: Dict[str, Any], options: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(answer.get("features"), list):
        raise _unreadable()
    places = [place for place in map(_geocoded_place, answer["features"]) if place]
    country = options.get("country") or ""
    kept = [place for place in places if place["country_code"] == country] if country else places
    # The service's order is kept, except that the one match it settled on comes first.
    resolution = _resolution(kept)
    if resolution == RESOLUTION_SINGLE:
        kept.sort(key=lambda place: place["confidence"] != "High")
    matches = kept[:options["limit"]]
    if resolution == RESOLUTION_NONE:
        summary = "No place matched."
    elif resolution == RESOLUTION_SINGLE:
        summary = "One clear match." if len(kept) == 1 else "One clear match, listed first, with weaker ones after it."
    else:
        summary = "More than one place could be meant. Show these and ask which one; do not choose."
    result: Dict[str, Any] = {
        "resolution": resolution,
        "matches": matches,
        "result_count": len(matches),
        "more_available": len(kept) > len(matches),
        "summary": summary,
    }
    if country:
        result["left_out_by_country"] = len(places) - len(kept)
    return result


def normalize_address(answer: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(answer.get("features"), list):
        raise _unreadable()
    for feature in answer["features"]:
        place = _geocoded_place(feature)
        if place:
            address = _dict(_dict(_dict(feature).get("properties")).get("address"))
            districts = [_text(_dict(item).get("name")) for item in _list(address.get("adminDistricts"))]
            parts = {
                "street": _text(address.get("addressLine")),
                "neighborhood": _text(address.get("neighborhood")),
                "locality": _text(address.get("locality")),
                "districts": [name for name in districts if name],
                "postal_code": _text(address.get("postalCode")),
                "country": _text(_dict(address.get("countryRegion")).get("name")),
            }
            return {
                "place": place,
                "address_parts": {key: value for key, value in parts.items() if value},
                "result_count": 1,
                "summary": "Found the nearest address or area.",
            }
    return {"place": None, "result_count": 0, "summary": "Azure Maps has no address for that point."}


def normalize_nearby(answer: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(answer.get("results"), list):
        raise _unreadable()
    places = []
    for item in answer["results"]:
        item = _dict(item)
        poi, position = _dict(item.get("poi")), _dict(item.get("position"))
        point = _answer_point([position.get("lon"), position.get("lat")])
        if point is None:
            continue
        place = _place(
            point[0], point[1], _text(poi.get("name")), _text(_dict(item.get("address")).get("freeformAddress")),
            "azure_maps_search", _text(item.get("id")),
        )
        distance = item.get("dist")
        if isinstance(distance, (int, float)) and not isinstance(distance, bool):
            place["distance_m"] = round(distance)
        place["categories"] = [name for name in _list(poi.get("categories")) if isinstance(name, str)][:5]
        places.append(place)
    places.sort(key=lambda place: place.get("distance_m", math.inf))
    total = _dict(answer.get("summary")).get("totalResults")
    more = isinstance(total, int) and total > len(answer["results"])
    return {
        "places": places,
        "result_count": len(places),
        "more_available": more,
        "summary": f"Found {len(places)} nearby{', with more available' if more else ''}." if places else "Nothing found nearby.",
    }


def simplify_line(points: List[List[float]], limit: int) -> List[List[float]]:
    """At most ``limit`` of the line's own points, dropping those that change its shape least.

    Visvalingam's method: repeatedly drop the point whose triangle with its two neighbours is
    smallest. The first and last points always stay.
    """
    count = len(points)
    if count <= limit:
        return points
    # A degree of longitude is shorter away from the equator.
    scale = math.cos(math.radians(sum(point[1] for point in points) / count))
    previous, following = list(range(-1, count - 1)), list(range(1, count + 1))
    version, dropped = [0] * count, [False] * count

    def area(index: int) -> float:
        (ax, ay), (bx, by), (cx, cy) = points[previous[index]], points[index], points[following[index]]
        return abs((bx - ax) * (cy - ay) - (cx - ax) * (by - ay)) * scale

    heap = [(area(index), index, 0) for index in range(1, count - 1)]
    heapq.heapify(heap)
    remaining, floor = count, 0.0
    while remaining > limit and heap:
        size, index, seen = heapq.heappop(heap)
        if dropped[index] or seen != version[index]:
            continue
        floor = max(floor, size)
        dropped[index] = True
        remaining -= 1
        before, after = previous[index], following[index]
        following[before], previous[after] = after, before
        for neighbour in (before, after):
            if 0 < neighbour < count - 1:
                version[neighbour] += 1
                heapq.heappush(heap, (max(floor, area(neighbour)), neighbour, version[neighbour]))
    return [point for index, point in enumerate(points) if not dropped[index]]


def _line(coordinates: Any) -> List[List[float]]:
    """The points of a line from the service, about a meter apart at least, without repeats."""
    line: List[List[float]] = []
    for item in _list(coordinates):
        point = _answer_point(item)
        if point is None:
            continue
        rounded = [round(point[0], 5), round(point[1], 5)]
        if not line or line[-1] != rounded:
            line.append(rounded)
    return line


def _seconds(value: Any) -> Optional[int]:
    return round(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _travel(properties: Dict[str, Any]) -> Dict[str, Any]:
    travel = {
        "distance_m": _seconds(properties.get("distanceInMeters")),
        "duration_s": _seconds(properties.get("durationInSeconds")),
        "duration_traffic_s": _seconds(properties.get("durationTrafficInSeconds")),
        "departure_at": _text(properties.get("departureAt")) or None,
        "arrival_at": _text(properties.get("arrivalAt")) or None,
    }
    return {key: value for key, value in travel.items() if value is not None}


def _points_note(kept: int, total: int) -> str:
    return f"The line was simplified from {total} to {kept} points; its shape is kept but small bends are not."


def normalize_route(answer: Dict[str, Any], body: Dict[str, Any], options: Dict[str, Any]) -> Dict[str, Any]:
    route = next(
        (
            feature for feature in _list(answer.get("features"))
            if _dict(_dict(feature).get("properties")).get("type") == "RoutePath"
        ),
        None,
    )
    if route is None:
        raise _unreadable()
    geometry, properties = _dict(route.get("geometry")), _dict(route.get("properties"))
    parts = [geometry.get("coordinates")] if geometry.get("type") == "LineString" else _list(geometry.get("coordinates"))
    line = _line([point for part in parts for point in _list(part)])
    travel = _travel(properties)
    if len(line) < 2 or "distance_m" not in travel or "duration_s" not in travel:
        raise _unreadable()
    drawn = simplify_line(line, options["max_points"])
    stops = [
        {"label": label or f"Stop {index + 1}", "longitude": lon, "latitude": lat}
        for index, (lon, lat, label) in enumerate(options["stops"])
    ]
    result: Dict[str, Any] = {
        "mode": body["mode"],
        **travel,
        "legs": [
            {"from": stops[index]["label"], "to": stops[index + 1]["label"], **_travel(_dict(leg))}
            for index, leg in enumerate(_list(properties.get("legs"))[:len(stops) - 1])
        ],
        "stops": stops,
        "path": {
            "kind": "path",
            "label": f"{stops[0]['label']} to {stops[-1]['label']}",
            "coordinates": drawn,
            "source": {"system": "azure_maps_route"},
        },
        "point_count": len(drawn),
        "simplified": len(drawn) < len(line),
        "result_count": 1,
        "summary": "Found a route. Pass path to the map unchanged.",
    }
    if result["simplified"]:
        result["original_point_count"] = len(line)
        result["simplified_note"] = _points_note(len(drawn), len(line))
    return result


def normalize_reachable_area(answer: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    polygon = next(
        (
            geometry for geometry in (_dict(_dict(feature).get("geometry")) for feature in _list(answer.get("features")))
            if geometry.get("type") == "Polygon"
        ),
        None,
    )
    rings = _list(_dict(polygon).get("coordinates"))
    ring = _line(rings[0]) if rings else []
    if ring and ring[0] != ring[-1]:
        ring.append(list(ring[0]))
    if len(ring) < 4:
        raise _unreadable()
    drawn = simplify_line(ring, DEFAULT_ROUTE_POINTS)
    if body.get("seconds"):
        minutes = body["seconds"] / 60
        budget: Dict[str, Any] = {"minutes": round(minutes, 2)}
        label = f"Within {minutes:g} minutes ({body['mode']})"
    else:
        budget = {"meters": body["meters"]}
        label = f"Within {body['meters'] / 1000:g} km ({body['mode']})"
    result: Dict[str, Any] = {
        "mode": body["mode"],
        "budget": budget,
        "center": {"label": "Start", "longitude": body["longitude"], "latitude": body["latitude"]},
        "area": {
            "kind": "area",
            "label": label,
            "coordinates": drawn,
            "source": {"system": "azure_maps_route_range"},
        },
        "point_count": len(drawn),
        "simplified": len(drawn) < len(ring),
        "result_count": 1,
        "summary": "Found the reachable area. Pass area to the map unchanged.",
    }
    if result["simplified"]:
        result["original_point_count"] = len(ring)
        result["simplified_note"] = _points_note(len(drawn), len(ring))
    return result


def _named(value: Any, name: str) -> Any:
    """A field whatever its capitals. The reference shows ``timeZones`` and older answers ``TimeZones``."""
    wanted = name.lower()
    return next((item for key, item in _dict(value).items() if str(key).lower() == wanted), None)


def _offset(value: Any) -> Optional[timedelta]:
    match = re.fullmatch(r"([+-]?)(\d{1,2}):(\d{2})(?::(\d{2}))?", _text(value))
    if not match:
        return None
    sign, hours, minutes, seconds = match.groups()
    offset = timedelta(hours=int(hours), minutes=int(minutes), seconds=int(seconds or 0))
    return -offset if sign == "-" else offset


def _offset_text(offset: timedelta) -> str:
    minutes = round(offset.total_seconds() / 60)
    return f"{'-' if minutes < 0 else '+'}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"


def normalize_timezone(answer: Dict[str, Any]) -> Dict[str, Any]:
    zones = _named(answer, "timeZones")
    if not isinstance(zones, list):
        raise _unreadable()
    if not zones:
        return {"timezone_id": None, "result_count": 0, "summary": "Azure Maps has no time zone for that point."}
    zone = zones[0]
    names, reference = _named(zone, "names"), _named(zone, "referenceTime")
    standard, daylight = _offset(_named(reference, "standardOffset")), _offset(_named(reference, "daylightSavings"))
    if standard is None:
        raise _unreadable()
    daylight = daylight or timedelta(0)
    in_effect = bool(daylight)
    return {
        "timezone_id": _text(_named(zone, "id")),
        "name": _text(_named(names, "daylight" if in_effect else "standard")) or _text(_named(names, "generic")),
        "abbreviation": _text(_named(reference, "tag")),
        "utc_offset": _offset_text(standard + daylight),
        "daylight_saving_in_effect": in_effect,
        "local_time": _text(_named(reference, "wallTime")),
        "result_count": 1,
        "summary": "Found the time zone.",
    }
