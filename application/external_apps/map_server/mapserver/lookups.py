# lookups.py
"""Azure Maps lookups for SimpleChat: places, addresses, nearby places, routes, reachable areas and time zones.

Each endpoint takes a small typed request (``models.py``), builds the one Azure Maps call it stands for
and returns Azure Maps' JSON as it came. SimpleChat turns that into results. This is not a general
proxy: a caller can't choose the path, the host or the parameters, and the limits in ``models.py`` hold
whatever the caller sends.

SimpleChat builds the same calls for actions that sign in to Azure Maps themselves
(``functions_azure_maps_services.py``), and a functional test keeps the two equal.

What a person looks up can be personal, so the log carries the operation, status and duration only.
"""

import json
import logging
import time
from typing import Any, Awaitable, Callable, Dict, Optional

import httpx

from .errors import MapServerError
from .models import (
    GeocodeRequest,
    PointRequest,
    ReachableAreaRequest,
    RouteRequest,
    SearchRequest,
    TimezoneRequest,
)
from .settings import Settings

LOGGER = logging.getLogger("mapserver.lookups")

GEOCODE_API_VERSION = "2025-01-01"
SEARCH_API_VERSION = "1.0"
ROUTE_API_VERSION = "2025-01-01"
TIMEZONE_API_VERSION = "1.0"
LOOKUP_TIMEOUT_SECONDS = 20
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
GEO_JSON_CONTENT_TYPE = "application/geo+json"


def _pair(first: float, second: float) -> str:
    return f"{float(first)},{float(second)}"


def geocode_call(body: GeocodeRequest) -> Dict[str, Any]:
    params: Dict[str, Any] = {"api-version": GEOCODE_API_VERSION, "query": body.query, "top": body.limit}
    if body.longitude is not None and body.latitude is not None:
        params["coordinates"] = _pair(body.longitude, body.latitude)
    return {"method": "GET", "path": "/geocode", "params": params, "json": None}


def reverse_geocode_call(body: PointRequest) -> Dict[str, Any]:
    params = {"api-version": GEOCODE_API_VERSION, "coordinates": _pair(body.longitude, body.latitude)}
    return {"method": "GET", "path": "/reverseGeocode", "params": params, "json": None}


def search_call(body: SearchRequest) -> Dict[str, Any]:
    params = {
        "api-version": SEARCH_API_VERSION,
        "query": body.query,
        "lat": body.latitude,
        "lon": body.longitude,
        "radius": body.radius_m,
        "limit": body.limit,
        "idxSet": "POI",
    }
    return {"method": "GET", "path": "/search/fuzzy/json", "params": params, "json": None}


def route_call(body: RouteRequest) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": list(stop)},
                "properties": {"pointIndex": index, "pointType": "waypoint"},
            }
            for index, stop in enumerate(body.stops)
        ],
        "travelMode": body.mode,
        "routeOutputOptions": ["routePath"],
    }
    if body.avoid:
        payload["avoid"] = list(body.avoid)
    if body.depart_at:
        payload["departAt"] = body.depart_at
    return {"method": "POST", "path": "/route/directions", "params": {"api-version": ROUTE_API_VERSION}, "json": payload}


def reachable_area_call(body: ReachableAreaRequest) -> Dict[str, Any]:
    properties: Dict[str, Any] = {"travelMode": body.mode}
    if body.seconds:
        properties["timeBudgetInSec"] = body.seconds
    else:
        properties["distanceBudgetInMeters"] = body.meters
    payload = {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [body.longitude, body.latitude]},
        "properties": properties,
    }
    return {"method": "POST", "path": "/route/range", "params": {"api-version": ROUTE_API_VERSION}, "json": payload}


def timezone_call(body: TimezoneRequest) -> Dict[str, Any]:
    # This API takes latitude first.
    params = {"api-version": TIMEZONE_API_VERSION, "query": _pair(body.latitude, body.longitude)}
    if body.at:
        params["timeStamp"] = body.at
    return {"method": "GET", "path": "/timezone/byCoordinates/json", "params": params, "json": None}


class LookupService:
    """Sends lookups to Azure Maps with the map server's own sign-in, which it shares with the tiles."""

    def __init__(
        self,
        settings: Settings,
        *,
        auth_headers: Callable[[], Awaitable[Dict[str, str]]],
        configured: Callable[[], bool],
        http_client: Optional[httpx.AsyncClient] = None,
    ):
        self._settings = settings
        self._auth_headers = auth_headers
        self._configured = configured
        self._http = http_client
        self._owns_http = http_client is None

    async def send(self, operation: str, call: Dict[str, Any]) -> bytes:
        """Azure Maps' JSON answer to one call, as it came."""
        if not self._configured():
            raise MapServerError(
                404, "lookups_unavailable", "Location lookup isn't configured: the map server has no Azure Maps account.",
            )
        started = time.monotonic()
        status = "failed"
        try:
            content = await self._send(call)
            status = "ok"
            return content
        except MapServerError as exc:
            status = exc.code
            raise
        finally:
            duration = round((time.monotonic() - started) * 1000)
            LOGGER.info(f"[MAP_SERVER_LOOKUPS] {operation} finished: {status} in {duration} ms.")

    async def _send(self, call: Dict[str, Any]) -> bytes:
        headers = {"Accept": "application/json", **await self._auth_headers()}
        content = None
        if call["json"] is not None:
            headers["Content-Type"] = GEO_JSON_CONTENT_TYPE
            content = json.dumps(call["json"]).encode("utf-8")
        chunks, size = [], 0
        try:
            async with self._client().stream(
                call["method"], f"{self._settings.azure_maps_endpoint}{call['path']}",
                params=call["params"], headers=headers, content=content, timeout=LOOKUP_TIMEOUT_SECONDS,
            ) as response:
                self._check_status(response.status_code)
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > MAX_RESPONSE_BYTES:
                        raise MapServerError(502, "lookup_upstream_error", "The Azure Maps answer was too large.")
                    chunks.append(chunk)
        except httpx.HTTPError as exc:
            raise MapServerError(502, "lookup_upstream_error", "Azure Maps didn't respond.") from exc
        answer = b"".join(chunks)
        try:
            parsed = json.loads(answer)
        except ValueError as exc:
            raise MapServerError(502, "lookup_upstream_error", "Azure Maps sent an unreadable answer.") from exc
        if not isinstance(parsed, dict):
            raise MapServerError(502, "lookup_upstream_error", "Azure Maps sent an unreadable answer.")
        return answer

    @staticmethod
    def _check_status(status: int) -> None:
        if status == 200:
            return
        if status == 429:
            raise MapServerError(429, "lookup_rate_limited", "Azure Maps is limiting requests right now.")
        if status in (400, 404):
            raise MapServerError(422, "lookup_not_answered", "Azure Maps couldn't answer that lookup as asked.")
        if status in (401, 403):
            raise MapServerError(502, "lookup_auth_failed", "Azure Maps refused the map server's sign-in.")
        raise MapServerError(502, "lookup_upstream_error", "Azure Maps returned an error.")

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient()
        return self._http

    async def close(self) -> None:
        if self._owns_http and self._http is not None:
            await self._http.aclose()
            self._http = None
