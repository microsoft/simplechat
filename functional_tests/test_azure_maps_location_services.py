#!/usr/bin/env python3
# test_azure_maps_location_services.py
"""
Functional test for the Azure Maps action's location lookups.
Version: 1.0.478
Implemented in: 1.0.346

This test ensures that place, address, nearby, route, reachable area and time zone lookups build the
documented Azure Maps calls, return results the map functions accept unchanged, never choose between
places that could both be meant, respect their limits and switches on both map sources, and keep what
a person looks up out of every log. It runs the real map server app in memory for the shared source,
and checks that SimpleChat and the map server build the same Azure Maps calls.
"""

import contextlib
import importlib
import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import requests

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "application" / "single_app"
sys.path.insert(0, str(ROOT / "functional_tests"))

from test_support import map_server_harness as harness  # noqa: E402
from test_support.raster_layer_stub import raster_layers_stub  # noqa: E402

from mapserver import lookups as server_lookups  # noqa: E402
from mapserver import models as server_models  # noqa: E402
from mapserver.lookups import LookupService  # noqa: E402

SECRET_QUERY = "17 Private Lane, Smalltown"
KEY = "maps-secret-key"
ALL_GROUPS = {"place_lookup": True, "routing": True, "nearby_search": True}
LOOKUP_NAMES = ["find_place", "describe_location", "get_timezone", "get_route", "get_reachable_area", "search_nearby"]
LOADED = (
    "functions_azure_maps", "functions_azure_maps_services", "functions_workflow_assist_limits",
    "functions_azure_maps_lookup_limits", "shared_map_settings", "functions_shared_maps",
    "functions_shared_map_action", "functions_azure_maps_lookup_action",
    "semantic_kernel_plugins", "semantic_kernel_plugins.base_plugin",
    "semantic_kernel_plugins.plugin_invocation_logger", "semantic_kernel_plugins.azure_maps_openlayers_plugin",
)


# --- Answers in Azure Maps' documented shapes ---


def geocoded(address, longitude, latitude, *, confidence="High", codes=("Good",), kind="Address", iso="US"):
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [longitude, latitude]},
        "properties": {
            "type": kind, "confidence": confidence, "matchCodes": list(codes),
            "address": {
                "formattedAddress": address, "addressLine": address.split(",")[0], "locality": "Springfield",
                "postalCode": "00000", "adminDistricts": [{"name": "Some State"}],
                "countryRegion": {"name": "Country", "ISO": iso},
            },
        },
    }


def places(*features):
    return {"type": "FeatureCollection", "features": list(features)}


NEARBY = {
    "summary": {"numResults": 2, "totalResults": 40},
    "results": [
        {"id": "poi-far", "dist": 912.4, "poi": {"name": "Far Clinic", "categories": ["clinic"]},
         "address": {"freeformAddress": "2 Far St"}, "position": {"lat": 47.62, "lon": -122.33}},
        {"id": "poi-near", "dist": 80.2, "poi": {"name": "Near Clinic", "categories": ["clinic"]},
         "address": {"freeformAddress": "1 Near St"}, "position": {"lat": 47.61, "lon": -122.34}},
    ],
}


def route_answer(count):
    points = [[-122.0 + index * 0.001, 47.0 + (index % 7) * 0.0005] for index in range(count)]
    half = count // 2
    return {
        "type": "FeatureCollection",
        "features": [
            {"type": "Feature", "geometry": {"type": "Point", "coordinates": points[0]}, "properties": {"type": "Waypoint"}},
            {
                "type": "Feature",
                "geometry": {"type": "MultiLineString", "coordinates": [points[:half + 1], points[half:]]},
                "properties": {
                    "type": "RoutePath", "distanceInMeters": 15300.4, "durationInSeconds": 1200, "durationTrafficInSeconds": 1410,
                    "departureAt": "2027-03-01T09:00:00-08:00", "arrivalAt": "2027-03-01T09:20:00-08:00",
                    "legs": [{"distanceInMeters": 15300.4, "durationInSeconds": 1200}],
                },
            },
        ],
    }


AREA = {
    "type": "FeatureCollection",
    "features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-122.3, 47.6]}, "properties": {"type": "center"}},
        {"type": "Feature", "properties": {"type": "boundary"},
         "geometry": {"type": "Polygon", "coordinates": [[[-122.4, 47.5], [-122.2, 47.5], [-122.2, 47.7], [-122.4, 47.5]]]}},
    ],
}
TIMEZONE = {
    "timeZones": [{
        "id": "America/Los_Angeles",
        "names": {"generic": "Pacific Time", "standard": "Pacific Standard Time", "daylight": "Pacific Daylight Time"},
        "referenceTime": {
            "tag": "PDT", "standardOffset": "-08:00:00", "daylightSavings": "01:00:00", "wallTime": "2027-07-01T09:00:00-07:00",
        },
    }],
}


# --- Harness ---


class Upstream:
    """Stands in for Azure Maps for both sources, and records each call it got."""

    def __init__(self, answer=None, status=200):
        self.answer, self.status, self.calls = answer, status, []

    def direct(self, method, url, *, max_bytes, headers, params, timeout, data=None):
        self.calls.append(SimpleNamespace(method=method, url=url, headers=headers, params=params, body=json.loads(data) if data else None))
        if isinstance(self.answer, Exception):
            raise self.answer
        return SimpleNamespace(status_code=self.status, json=lambda: self.answer)

    def server(self, request):
        self.calls.append(SimpleNamespace(
            method=request.method, url=str(request.url), headers=dict(request.headers),
            params=dict(request.url.params), body=json.loads(request.content) if request.content else None,
        ))
        return httpx.Response(self.status, json=self.answer)


class MemoryStore:
    def __init__(self):
        self.documents = {}

    def read(self, document_id):
        return self.documents.get(document_id)

    def create(self, document):
        self.documents[document["id"]] = {**document, "_etag": "1"}

    def replace(self, document, etag):
        self.documents[document["id"]] = {**document, "_etag": str(int(etag) + 1)}


def _stub(name, **attributes):
    module = types.ModuleType(name)
    module.__dict__.update(attributes)
    return module


@contextlib.contextmanager
def app_modules(*, settings=None, client=None):
    """The real action modules with SimpleChat's stores and sign-in stubbed, restored afterwards."""
    logs = []
    state = SimpleNamespace(
        logs=logs, store=MemoryStore(),
        settings={
            "enable_azure_maps_lookups": True, "enable_shared_map_server": True,
            "shared_map_server_url": "http://localhost", "shared_map_server_audience": harness.AUDIENCE, **(settings or {}),
        },
    )

    def log_event(message, extra=None, **_options):
        logs.append(json.dumps([str(message), extra], default=str))

    frame = SimpleNamespace(
        identity=SimpleNamespace(user_id="user-1", conversation_id="conv-1"), invocation_id="i-1", depth=0,
        budget=SimpleNamespace(root_id="r-1", record_tool_invocation=lambda invocation: None),
    )
    stubs = {
        "config": _stub("config", SECRET_KEY="functional-test-secret", cosmos_conversations_container=None, cosmos_settings_container=None),
        "functions_raster_layers": raster_layers_stub(),
        "functions_appinsights": _stub("functions_appinsights", log_event=log_event, get_appinsights_logger=lambda: None),
        "functions_debug": _stub("functions_debug", debug_print=lambda *args, **kwargs: None),
        "functions_collaboration": _stub(
            "functions_collaboration", build_conversation_participation_context=None,
            get_collaboration_conversation_for_source=None, is_group_collaboration_conversation=None,
        ),
        "functions_group": _stub("functions_group", find_group_by_id=None, get_user_role_in_group=None),
        # A lookup never touches the map's record in Documents.
        "functions_map_data_layers": _stub("functions_map_data_layers", build_document_layer=None, resolve_layer_changes=None),
        "functions_map_artifacts": _stub(
            "functions_map_artifacts",
            MapAccess=None, attached_maps=None, conversation_map_access=None, list_new_map=None, map_document_id=None,
            note_map_changed=None, note_map_shown=None, record_map_use=None,
        ),
        "functions_settings": _stub("functions_settings", get_settings=lambda: state.settings),
        "functions_authentication": _stub(
            "functions_authentication", get_current_user_id=lambda: "user-1", get_current_user_info=lambda: {},
        ),
        "functions_workflow_assist": _stub("functions_workflow_assist", WorkflowAssistError=RuntimeError),
        "agent_execution_context": _stub(
            "agent_execution_context", current_agent_execution=lambda: frame, called_plugin_name=lambda name: None,
            running_plugin_name=lambda: None,
        ),
        "action_usage_context": _stub("action_usage_context", report_action_usage_failure=lambda: None),
        "action_usage": _stub("action_usage", current_action_origin=lambda: None, report_action_usage_failure=lambda: None),
    }
    saved = {name: sys.modules.get(name) for name in (*stubs, *LOADED)}
    sys.path.insert(0, str(APP_DIR))
    try:
        for name in LOADED:
            sys.modules.pop(name, None)
        sys.modules.update(stubs)
        state.services = importlib.import_module("functions_azure_maps_services")
        state.action = importlib.import_module("functions_azure_maps_lookup_action")
        state.limits = importlib.import_module("functions_azure_maps_lookup_limits")
        state.plugin = importlib.import_module("semantic_kernel_plugins.azure_maps_openlayers_plugin")
        state.shared_action = importlib.import_module("functions_shared_map_action")
        state.action.build_lookup_limiter = lambda current: state.limits.LookupLimiter(state.store, current)
        if client is not None:
            tokens = SimpleNamespace(token=lambda audience: harness.make_token(audience=audience))
            session = SimpleNamespace(request=lambda method, url, *, headers, json, params, timeout, allow_redirects: client.request(
                method, url, headers=headers, json=json, params=params,
            ))
            real_client = state.action.MapServerClient
            state.action.MapServerClient = lambda config: real_client(config, token_source=tokens, session=session)
        yield state
    finally:
        sys.path.remove(str(APP_DIR))
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


def direct_plugin(state, upstream, *, groups=ALL_GROUPS, key=KEY):
    state.services.guarded_probe_request = upstream.direct
    fields = {"map_source": "azure_maps"}
    if groups is not None:
        fields["lookup_groups"] = groups
    return state.plugin.AzureMapsOpenLayersPlugin(
        {"name": "maps", "endpoint": "https://atlas.microsoft.com", "auth": {"type": "key", "key": key}, "additionalFields": fields},
    )


def shared_plugin(state):
    return state.plugin.AzureMapsOpenLayersPlugin({
        "name": "maps", "auth": {"type": "key", "key": ""},
        "additionalFields": {"map_source": "shared_map_server", "lookup_groups": ALL_GROUPS},
    })


@contextlib.contextmanager
def map_server(upstream, *, configured=True):
    settings = harness.make_settings(**({"azure_maps_key": "server-key"} if configured else {}))

    async def headers():
        return {"subscription-key": "server-key"}

    service = LookupService(
        settings, auth_headers=headers, configured=lambda: configured,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(upstream.server)),
    )
    from mapserver.app import create_app
    from mapserver.auth import TokenValidator
    from mapserver.store import InMemoryMapStore
    from fastapi.testclient import TestClient

    app = create_app(
        settings, store=InMemoryMapStore(), lookup_service=service,
        token_validator=TokenValidator(settings, jwk_client=harness.StaticJwkClient()),
    )
    with TestClient(app) as client:
        yield client


# --- Tests ---


def test_find_place_returns_the_services_coordinates_and_maps_unchanged():
    upstream = Upstream(places(geocoded("1 Main St, Springfield", -89.6501481, 39.7817213)))
    with app_modules() as state:
        plugin = direct_plugin(state, upstream)
        found = plugin.find_place(query="1 Main  St ", near_json='{"longitude": -89.6, "latitude": 39.7}')
        assert found["success"] is True and found["resolution"] == "single", found
        match = found["matches"][0]
        assert (match["longitude"], match["latitude"], match["description"]) == (-89.650148, 39.781721, "1 Main St, Springfield")
        assert match["source"]["system"] == "azure_maps_geocoding" and match["confidence"] == "High"
        call = upstream.calls[0]
        assert (call.method, call.url) == ("GET", "https://atlas.microsoft.com/geocode")
        assert call.params == {"api-version": "2025-01-01", "query": "1 Main St", "top": 6, "coordinates": "-89.6,39.7"}
        assert call.headers["subscription-key"] == KEY and KEY not in json.dumps([call.url, call.params])

        drawn = plugin.create_map_visualization(title="Found", locations_json=json.dumps(found["matches"]))
        marker = drawn["map_payload"]["markers"][0]
        assert (marker["longitude"], marker["latitude"], marker["label"]) == (-89.650148, 39.781721, "1 Main St")


def test_ambiguous_places_are_returned_and_never_chosen():
    two_strong = places(geocoded("Springfield, A", -1, 1), geocoded("Springfield, B", -2, 2))
    two_weak = places(geocoded("X", -1, 1, confidence="Medium"), geocoded("Y", -2, 2, confidence="Low"))
    marked = places(geocoded("X", -1, 1, codes=("Ambiguous",)))
    settled = places(geocoded("Weak", -1, 1, confidence="Low"), geocoded("Strong", -2, 2))
    broader = places(geocoded("County", -1, 1, confidence="Medium", codes=("UpHierarchy",)))
    with app_modules() as state:
        def ask(answer, **options):
            return direct_plugin(state, Upstream(answer)).find_place(query="Springfield", **options)

        for answer, count in ((two_strong, 2), (two_weak, 2), (marked, 1)):
            result = ask(answer)
            assert (result["resolution"], len(result["matches"])) == ("ambiguous", count), result
            assert "do not choose" in result["summary"]
        one = ask(settled)
        assert one["resolution"] == "single" and [match["label"] for match in one["matches"]] == ["Strong", "Weak"]
        assert "broader area" in ask(broader)["matches"][0]["match_note"].lower()
        none = ask(places())
        assert (none["success"], none["resolution"], none["matches"]) == (True, "none", [])

        # The cap says there are more. One extra is asked for, so it is never a guess.
        many = places(*[geocoded(f"Place {index}", index, 1) for index in range(4)])
        capped = ask(many, limit=3)
        assert (len(capped["matches"]), capped["more_available"], capped["resolution"]) == (3, True, "ambiguous")

        mixed = places(geocoded("Paris, Texas", -95.5, 33.6), geocoded("Paris", 2.35, 48.85, iso="FR"))
        filtered = ask(mixed, country="fr")
        assert (filtered["resolution"], filtered["left_out_by_country"]) == ("single", 1)
        assert filtered["matches"][0]["country_code"] == "FR"


def test_addresses_nearby_places_and_time_zones():
    with app_modules() as state:
        upstream = Upstream(places(geocoded("1 Main St, Springfield", -89.65, 39.78)))
        address = direct_plugin(state, upstream).describe_location(-89.65, 39.78)
        assert address["place"]["description"] == "1 Main St, Springfield"
        assert address["address_parts"]["districts"] == ["Some State"]
        assert upstream.calls[0].params == {"api-version": "2025-01-01", "coordinates": "-89.65,39.78"}
        assert direct_plugin(state, Upstream(places())).describe_location(0, 0)["place"] is None

        upstream = Upstream(NEARBY)
        nearby = direct_plugin(state, upstream).search_nearby("clinic", "[-122.34, 47.61]", radius_m=90000, limit=99)
        assert [place["label"] for place in nearby["places"]] == ["Near Clinic", "Far Clinic"]
        assert nearby["places"][0]["distance_m"] == 80 and nearby["more_available"] is True
        params = upstream.calls[0].params
        assert (params["radius"], params["limit"], params["idxSet"], params["api-version"]) == (50000, 25, "POI", "1.0")

        upstream = Upstream(TIMEZONE)
        zone = direct_plugin(state, upstream).get_timezone(-122.3, 47.6, at="2027-07-01T16:00:00Z")
        assert (zone["timezone_id"], zone["utc_offset"], zone["daylight_saving_in_effect"]) == ("America/Los_Angeles", "-07:00", True)
        assert zone["name"] == "Pacific Daylight Time"
        assert upstream.calls[0].params["query"] == "47.6,-122.3", "this API takes latitude first"

        # The reference shows camelCase; an answer in PascalCase reads the same.
        def pascal(value):
            if isinstance(value, dict):
                return {key[0].upper() + key[1:]: pascal(item) for key, item in value.items()}
            return [pascal(item) for item in value] if isinstance(value, list) else value

        again = direct_plugin(state, Upstream(pascal(TIMEZONE))).get_timezone(-122.3, 47.6)
        assert again == zone


def test_routes_and_areas_draw_without_reformatting():
    stops = json.dumps([{"longitude": -122.0, "latitude": 47.0, "label": "A"}, {"longitude": -120.8, "latitude": 47.0, "label": "B"}])
    with app_modules() as state:
        upstream = Upstream(route_answer(1200))
        plugin = direct_plugin(state, upstream)
        route = plugin.get_route(stops, mode="truck", depart_at="2027-03-01T09:00:00-08:00", avoid_json='["tolls", "ferries"]')
        assert (route["distance_m"], route["duration_s"], route["duration_traffic_s"]) == (15300, 1200, 1410)
        assert route["legs"][0]["from"] == "A" and route["legs"][0]["to"] == "B"
        assert (route["point_count"], route["simplified"], route["original_point_count"]) == (500, True, 1200)
        assert "1200" in route["simplified_note"]
        line = route["path"]["coordinates"]
        assert line[0] == [-122.0, 47.0] and line[-1][0] == pytest.approx(-120.801)
        call = upstream.calls[0]
        assert (call.method, call.url) == ("POST", "https://atlas.microsoft.com/route/directions")
        assert call.body["avoid"] == ["tollRoads", "ferries"] and call.body["routeOutputOptions"] == ["routePath"]
        assert call.headers["Content-Type"] == "application/geo+json"
        assert plugin.get_route(stops, max_points=5000)["simplified"] is False, "1,200 points are under the 2,000 limit"

        plugin = direct_plugin(state, Upstream(AREA))
        area = plugin.get_reachable_area('{"longitude": -122.3, "latitude": 47.6}', minutes=30)
        assert area["area"]["coordinates"][0] == area["area"]["coordinates"][-1] and area["budget"] == {"minutes": 30.0}

        drawn = plugin.create_map_visualization(
            title="Trip", locations_json=json.dumps(route["stops"]),
            paths_json=json.dumps([route["path"]]), areas_json=json.dumps([area["area"]]),
        )
        assert drawn["success"] is True, drawn
        payload = drawn["map_payload"]
        assert payload["paths"][0]["coordinates"] == line and payload["areas"][0]["coordinates"] == area["area"]["coordinates"]

        features = state.shared_action.collect_feature_inputs("[]", json.dumps(route["stops"]), json.dumps([route["path"]]), json.dumps([area["area"]]))
        from mapserver.validation import normalize_feature
        kinds = [normalize_feature(feature, index)[0] for index, feature in enumerate(features)]
        assert [item["kind"] for item in kinds] == ["point", "point", "path", "area"]
        assert kinds[2]["source"] == {"system": "azure_maps_route"}, "the change log can say where the line came from"


def test_simplifying_keeps_the_shape():
    with app_modules() as state:
        corner = [[index * 0.01, 0.0] for index in range(101)] + [[1.0, index * 0.01] for index in range(1, 101)]
        assert state.services.simplify_line(corner, 3) == [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]]
        assert state.services.simplify_line(corner, 500) is corner


def test_requests_that_make_no_sense_are_refused_before_anything_is_sent_or_counted():
    two = "[[0, 0], [1, 1]]"
    with app_modules() as state:
        upstream = Upstream({})
        plugin = direct_plugin(state, upstream)
        refused = [
            plugin.find_place(""), plugin.find_place("x" * 301), plugin.find_place("x", country="USA"),
            plugin.find_place("x", near_json="nope"), plugin.describe_location(10, 95), plugin.describe_location("east", 1),
            plugin.describe_location(float("nan"), 1), plugin.search_nearby("cafe", ""), plugin.get_route("[[0, 0]]"),
            plugin.get_route(json.dumps([[0, 0]] * 26)), plugin.get_route(two, avoid_json='["dragons"]'),
            plugin.get_route(two, mode="walking", avoid_json='["tolls"]'), plugin.get_route(two, depart_at="2027-03-01T09:00:00"),
            plugin.get_reachable_area("[0, 0]"), plugin.get_reachable_area("[0, 0]", minutes=5, meters=5),
            plugin.get_reachable_area("[0, 0]", minutes=121), plugin.get_timezone(0, 0, at="tomorrow"),
        ]
        assert {result["error_type"] for result in refused} == {"invalid_request"}, refused
        for result in (plugin.get_route(two, mode="bicycle"), plugin.get_reachable_area("[0, 0]", minutes=5, mode="walking")):
            assert result["error_type"] == "mode_not_supported" and "driving" in result["error"], result
        assert upstream.calls == [] and state.store.documents == {}


def test_failures_are_typed_and_say_nothing_of_the_query():
    cases = [
        (Upstream({}, 401), "lookup_auth_failed"), (Upstream({}, 429), "lookup_rate_limited"), (Upstream({}, 500), "lookup_unavailable"),
        (Upstream({"error": SECRET_QUERY}, 400), "lookup_not_answered"), (Upstream([], 200), "lookup_unavailable"),
        (Upstream(requests.ConnectionError(SECRET_QUERY)), "lookup_unavailable"), (Upstream(RuntimeError(SECRET_QUERY)), "unexpected"),
    ]
    with app_modules() as state:
        for upstream, code in cases:
            result = direct_plugin(state, upstream).find_place(SECRET_QUERY)
            assert (result["success"], result["error_type"], result["outcome"]) == (False, code, "failed"), result
            assert "Private" not in json.dumps(result)
        assert direct_plugin(state, Upstream({}, 400)).get_route("[[0, 0], [1, 1]]")["error_type"] == "no_route"
        before = len(state.store.documents)
        assert direct_plugin(state, Upstream({}), key="").find_place("x")["error_type"] == "lookup_auth_failed"
        assert len(state.store.documents) == before


def test_nothing_a_person_looks_up_reaches_a_log():
    from opentelemetry.instrumentation.utils import is_instrumentation_enabled

    seen = []
    with app_modules() as state:
        upstream = Upstream(places(geocoded(SECRET_QUERY, -71.123456, 42.654321)))
        plugin = direct_plugin(state, upstream)
        inner = state.services.guarded_probe_request

        def watched(*args, **options):
            seen.append(is_instrumentation_enabled())
            return inner(*args, **options)

        state.services.guarded_probe_request = watched
        plugin.find_place(query=SECRET_QUERY)
        plugin.describe_location(-71.123456, 42.654321)
        direct_plugin(state, Upstream(RuntimeError(SECRET_QUERY))).find_place(query=SECRET_QUERY)
        written = "\n".join(state.logs)
        for private in ("Private", "Smalltown", "71.123456", "42.654321", KEY):
            assert private not in written, private
        assert "find_place" in written and '"result_count": 1' in written and '"operation": "geocode"' in written
        # Dependency tracking records the whole URL, query included, so it is off for these calls.
        assert seen == [False, False] and is_instrumentation_enabled()

        # The conversation's own record of the call is complete, and other functions log as before.
        from semantic_kernel_plugins.plugin_invocation_logger import get_plugin_logger
        recorded = get_plugin_logger().invocations[0]
        assert recorded.parameters == {"query": SECRET_QUERY} and "log_content" not in recorded.to_safe_dict()
        state.logs.clear()
        plugin.create_map_visualization(title="Visible title", locations_json='[{"longitude": 1, "latitude": 2}]')
        assert "Visible title" in "\n".join(state.logs)


def test_switches_decide_which_functions_an_action_has():
    shared_names = [
        "open_map", "start_phase", "add_to_map", "update_map_feature", "retract_map_feature", "get_map_summary", "show_map",
        "export_map",
        "set_basemap",
    ]
    with app_modules() as state:
        def names(**options):
            return direct_plugin(state, Upstream({}), **options).get_functions()

        plain = direct_plugin(state, Upstream({}), groups=None)
        assert plain.get_functions() == ["create_map_visualization"]
        assert [method["name"] for method in plain.metadata["methods"]] == ["create_map_visualization"]
        assert "lookup" not in plain.metadata["description"]
        assert names(groups={"routing": True, "place_lookup": "yes"}) == ["create_map_visualization", "get_route", "get_reachable_area"]
        assert names() == ["create_map_visualization", *LOOKUP_NAMES]
        full = direct_plugin(state, Upstream({}))
        assert [method["name"] for method in full.metadata["methods"]] == full.get_functions()
        assert set(full.get_kernel_plugin("maps").functions) == set(full.get_functions())
        assert set(LOOKUP_NAMES) <= full.READ_ONLY_FUNCTIONS
        assert shared_plugin(state).get_functions() == [*shared_names, *LOOKUP_NAMES]

        state.settings["enable_azure_maps_lookups"] = False
        assert names() == ["create_map_visualization"] and shared_plugin(state).get_functions() == shared_names
        assert full.find_place("x")["error_type"] == "lookup_turned_off"


def test_lookups_stop_at_the_conversations_limit():
    with app_modules(settings={"azure_maps_lookup_limit_per_conversation": 2}) as state:
        upstream = Upstream(places())
        plugin = direct_plugin(state, upstream)
        assert [plugin.find_place("x")["success"] for _ in range(2)] == [True, True]
        stopped = plugin.find_place("x")
        assert stopped["error_type"] == "lookup_rate_limited" and 0 < stopped["retry_after_seconds"] <= 600
        assert len(upstream.calls) == 2


def test_the_shared_source_looks_up_through_the_map_server():
    upstream = Upstream(places(geocoded("1 Main St, Springfield", -89.65, 39.78)))
    with map_server(upstream) as client, app_modules(client=client) as state:
        plugin = shared_plugin(state)
        found = plugin.find_place("1 Main St", near_json="[-89.6, 39.7]")
        assert found["success"] is True and found["matches"][0]["longitude"] == -89.65, found
        assert upstream.calls[0].headers["subscription-key"] == "server-key"
        upstream.answer = route_answer(10)
        assert plugin.get_route("[[-122, 47], [-121, 47]]")["distance_m"] == 15300
        upstream.answer = AREA
        assert plugin.get_reachable_area("[-122.3, 47.6]", meters=5000)["budget"] == {"meters": 5000}
        upstream.answer = NEARBY
        assert len(plugin.search_nearby("clinic", "[-122.3, 47.6]")["places"]) == 2
        upstream.answer = TIMEZONE
        assert plugin.get_timezone(-122.3, 47.6, at="2027-07-01T16:00:00Z")["utc_offset"] == "-07:00"
        upstream.answer = places()
        assert plugin.describe_location(0, 0)["place"] is None
        for status, code in ((429, "lookup_rate_limited"), (400, "lookup_not_answered"), (401, "lookup_unavailable"), (500, "lookup_unavailable")):
            upstream.status = status
            assert plugin.find_place("x")["error_type"] == code, status

    with map_server(upstream, configured=False) as client, app_modules(client=client) as state:
        result = shared_plugin(state).find_place("x")
        assert result["error_type"] == "location_lookup_not_configured" and "isn't configured" in result["error"]

    class OldServer:
        def request(self, *args, **kwargs):
            return SimpleNamespace(status_code=404, json=lambda: {"detail": "Not Found"})

    with app_modules(client=OldServer()) as state:
        assert shared_plugin(state).find_place("x")["error_type"] == "location_lookup_needs_update"


def test_both_sources_build_the_same_azure_maps_calls():
    with app_modules() as state:
        services = state.services
        stops = '[[-122.5, 47], {"longitude": -121, "latitude": 47.25}]'
        cases = [
            (services.OPERATION_GEOCODE, services.prepare_geocode("a b", "[-1, 2.5]", "", 3)[0], server_lookups.geocode_call, server_models.GeocodeRequest),
            (services.OPERATION_GEOCODE, services.prepare_geocode("a b", "", "US", 3)[0], server_lookups.geocode_call, server_models.GeocodeRequest),
            (services.OPERATION_REVERSE_GEOCODE, services.prepare_reverse_geocode(-1, 2), server_lookups.reverse_geocode_call, server_models.PointRequest),
            (services.OPERATION_SEARCH, services.prepare_search("fuel", "[-1, 2]"), server_lookups.search_call, server_models.SearchRequest),
            (services.OPERATION_ROUTE, services.prepare_route(stops, "truck", "2027-03-01T09:00:00Z", '["tolls"]')[0], server_lookups.route_call, server_models.RouteRequest),
            (services.OPERATION_ROUTE, services.prepare_route(stops)[0], server_lookups.route_call, server_models.RouteRequest),
            (services.OPERATION_REACHABLE_AREA, services.prepare_reachable_area("[-1, 2]", 120), server_lookups.reachable_area_call, server_models.ReachableAreaRequest),
            (services.OPERATION_REACHABLE_AREA, services.prepare_reachable_area("[-1, 2]", 0, 200000), server_lookups.reachable_area_call, server_models.ReachableAreaRequest),
            (services.OPERATION_TIMEZONE, services.prepare_timezone(-1, 2, "2027-03-01T09:00:00-05:00"), server_lookups.timezone_call, server_models.TimezoneRequest),
        ]
        for operation, body, build, model in cases:
            assert services.build_azure_maps_request(operation, body) == build(model(**json.loads(json.dumps(body)))), operation


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
