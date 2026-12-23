#!/usr/bin/env python3
# test_geospatial_plugin.py
"""
Functional test for the Geospatial action: its functions, its registration and its admin switch.
Version: 1.0.435
Implemented in: 1.0.386

This test ensures that an agent's call returns computed numbers with their unit and method, that a call
that cannot be answered says why, that coordinates never reach the logs, and that the type is registered
like every other built-in type and stops being offered, saved and run while an admin has it turned off.
"""

import importlib
import json
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP))

import functions_action_catalog as action_catalog  # noqa: E402
import geospatial_settings as rules  # noqa: E402
from test_support.app_source import run_definitions  # noqa: E402

ON, OFF = {"enable_geospatial_action": True}, {"enable_geospatial_action": False}
ACTION = {"id": "geo", "name": "spatial", "type": "geospatial", "endpoint": "internal://geospatial", "auth": {"type": "NoAuth"}}
CHART = {"id": "chart", "name": "charts", "type": "chart"}
SITE, AREA = "[-122.02, 47.5]", json.dumps({
    "type": "Polygon", "coordinates": [[[-122, 47], [-121, 47], [-121, 48], [-122, 48], [-122, 47]]],
})


@pytest.fixture
def plugin(monkeypatch):
    settings, logged = dict(ON), []
    modules = {
        "functions_settings": {"get_settings": lambda: settings},
        "functions_appinsights": {"log_event": lambda message, **extra: logged.append((message, extra))},
        "semantic_kernel_plugins.plugin_invocation_logger": {
            "plugin_function_logger": lambda _name, **options: lambda function: (
                setattr(function, "logger_options", options) or function
            ),
        },
    }
    for name, members in modules.items():
        module = types.ModuleType(name)
        vars(module).update(members)
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.delitem(sys.modules, "semantic_kernel_plugins.geospatial_plugin", raising=False)
    module = importlib.import_module("semantic_kernel_plugins.geospatial_plugin")
    instance = module.GeospatialPlugin(ACTION)
    yield types.SimpleNamespace(module=module, action=instance, settings=settings, logged=logged)
    sys.modules.pop("semantic_kernel_plugins.geospatial_plugin", None)


def test_each_function_answers(plugin):
    action = plugin.action
    results = [
        action.measure_distance("[-73.8, 40.6]", '{"type": "Point", "coordinates": [-0.5, 51.6]}'),
        action.measure_geometry(AREA),
        action.buffer_geometry(SITE, 500),
        action.relate_geometries(SITE, AREA, buffer_a_meters=5000),
        action.convert_coordinates("[-123, 0]", "EPSG:4326", "EPSG:32610"),
    ]
    for result in results:
        assert result["success"] is True and result["source_action_name"] == "spatial", result
        # A result list named items is read as a picture gallery.
        assert "items" not in result
        json.dumps(result, allow_nan=False)
    assert results[0]["distance"]["value"] == pytest.approx(5551759.4, abs=0.001)
    assert results[3]["overlap_share_of_a"]["unit"] == "%"


def test_a_call_that_cannot_be_answered_says_why(plugin):
    bow_tie = '{"type": "Polygon", "coordinates": [[[0, 0], [1, 1], [1, 0], [0, 1], [0, 0]]]}'
    refused = plugin.action.measure_geometry(bow_tie)
    assert refused["success"] is False and refused["outcome"] == "failed"
    assert refused["error_type"] == "invalid_geometry" and "Self-intersection" in refused["error"]
    repaired = plugin.action.measure_geometry(bow_tie, repair=True)
    assert repaired["success"] is True and "Repaired" in repaired["notes"][0]

    plugin.settings["geospatial_max_vertices"] = 100
    ring = [[index / 1000, 0] for index in range(120)]
    assert plugin.action.measure_geometry(json.dumps({"type": "LineString", "coordinates": ring}))["error_type"] == "too_large"

    plugin.settings.update(OFF)
    assert plugin.action.measure_distance("[0, 0]", "[1, 1]")["error"] == rules.GEOSPATIAL_SWITCHED_OFF_MESSAGE


def test_coordinates_stay_out_of_the_logs(plugin, monkeypatch):
    for name in plugin.module.FUNCTION_NAMES:
        assert getattr(plugin.module.GeospatialPlugin, name).logger_options == {"log_content": False}, name

    def fail(*_args, **_kwargs):
        raise RuntimeError("at -122.02 47.5")

    monkeypatch.setattr(plugin.module, "measure_geometry", fail)
    assert plugin.action.measure_geometry(AREA)["error_type"] == "unexpected"
    assert plugin.logged and "122" not in repr(plugin.logged)


def test_a_geojson_file_is_saved_in_the_calls_conversation(plugin, monkeypatch):
    saved = []

    def save(action, function, **options):
        if options["conversation_id"] is None:
            raise plugin.module.ActionFileError("A file can only be saved in a conversation.")
        saved.append((function, options))
        return {"file_name": options["file_name"], "artifact_message_id": "file-1"}

    place = ["owner", "conversation-1", ""]
    monkeypatch.setattr(plugin.module, "save_action_file", save)
    monkeypatch.setitem(sys.modules, "functions_shared_map_action", types.SimpleNamespace(invocation_context=lambda: place))
    result = plugin.action.create_geojson_file(json.dumps([{"type": "Feature", "geometry": json.loads(AREA)}]), "Survey: area")
    assert result["success"] is True and result["feature_count"] == 1
    assert result["file_name"] == "Survey area.geojson" and result["generated_file"]["artifact_message_id"] == "file-1"
    function, options = saved[0]
    assert function in plugin.action.PUBLISHED_FILE_FORMATS
    assert (options["user_id"], options["conversation_id"]) == ("owner", "conversation-1")
    assert json.loads(options["content"])["features"][0]["geometry"] == json.loads(AREA)

    assert plugin.action.create_geojson_file("[]")["error_type"] == "validation"
    place[1] = None
    assert plugin.action.create_geojson_file(SITE.join(['{"type": "Point", "coordinates": ', "}"]))["error_type"] == "file_not_saved"
    plugin.settings.update(OFF)
    assert plugin.action.create_geojson_file(AREA)["error"] == rules.GEOSPATIAL_SWITCHED_OFF_MESSAGE
    assert len(saved) == 1


def test_only_the_file_function_changes_anything_and_every_function_is_described(plugin):
    action = plugin.action
    assert set(action.get_functions()) - plugin.module.GeospatialPlugin.READ_ONLY_FUNCTIONS == {"create_geojson_file"}
    assert all(method["description"] for method in action.metadata["methods"])
    assert action.metadata["type"] == rules.GEOSPATIAL_PLUGIN_TYPE


def test_the_type_is_registered_with_nothing_to_configure():
    schema = json.loads((APP / "static" / "json" / "schemas" / "geospatial.definition.json").read_text("utf-8"))
    assert schema["allowedAuthTypes"] == ["NoAuth"]
    saved = rules.apply_geospatial_defaults({
        "type": "geospatial", "endpoint": "https://example.com", "auth": {"type": "key", "key": "x"}, "identity_id": "one",
    })
    assert saved == {"type": "geospatial", "endpoint": "internal://geospatial", "auth": {"type": "NoAuth"}}
    assert rules.geospatial_setting_errors(saved) == []
    assert [path for _message, path in rules.geospatial_setting_errors({"endpoint": "https://example.com"})] == ["endpoint", "auth.type"]
    for path in (
        "functions_governance.py", "static/js/admin/admin_governance.js", "../v2_ui/src/lib/governance.ts",
    ):
        source = (APP / path).read_text("utf-8")
        assert "geospatial" in source and "Geospatial" in source, path


def test_the_vertex_limit():
    assert rules.normalize_vertex_limit("") == rules.normalize_vertex_limit(None) == 20_000
    assert rules.normalize_vertex_limit("500") == 500
    for value in (99, 100_001, 1.5, True, "many"):
        with pytest.raises(ValueError, match="whole number from 100 to 100000"):
            rules.normalize_vertex_limit(value)


def test_the_switch_is_on_by_default_and_stops_the_type_when_off(monkeypatch):
    assert "'enable_geospatial_action': True," in (APP / "functions_settings.py").read_text("utf-8")
    assert rules.geospatial_run_refusal(ACTION, OFF) == rules.GEOSPATIAL_SWITCHED_OFF_MESSAGE
    assert rules.geospatial_run_refusal(ACTION, ON) is None
    assert rules.geospatial_run_refusal(CHART, OFF) is None

    namespace = {
        "GEOSPATIAL_PLUGIN_TYPE": rules.GEOSPATIAL_PLUGIN_TYPE,
        "GEOSPATIAL_SWITCHED_OFF_MESSAGE": rules.GEOSPATIAL_SWITCHED_OFF_MESSAGE,
        "is_geospatial_enabled": rules.is_geospatial_enabled,
        "PLANETARY_COMPUTER_PLUGIN_TYPE": "planetary_computer",
        "get_settings": lambda: OFF,
    }
    save_error = run_definitions(
        "route_backend_plugins.py", {"_action_type_save_error"}, namespace,
    )["_action_type_save_error"]
    assert save_error(ACTION, "personal") == rules.GEOSPATIAL_SWITCHED_OFF_MESSAGE
    # A personal save sends every action back; one kept from before must not block the others.
    assert save_error(ACTION, "personal", ACTION) is None
    assert save_error(CHART, "personal") is None
    namespace["get_settings"] = lambda: ON
    assert save_error(ACTION, "personal") is None

    settings = {"enable_semantic_kernel": True, "allow_user_plugins": True, "per_user_semantic_kernel": True}
    stored = [{**action, "user_id": "user-1"} for action in (ACTION, CHART)]
    container = types.SimpleNamespace(query_items=lambda **_kwargs: json.loads(json.dumps(stored)))
    governance = types.SimpleNamespace(filter_actions_by_action_type_access=lambda _user, actions, *_args: actions)
    monkeypatch.setattr(action_catalog, "_container", lambda _scope: container)
    monkeypatch.setattr(action_catalog, "import_module", lambda name: {"functions_governance": governance}[name])

    def offered(switch):
        catalog = action_catalog.build_accessible_action_catalog("user-1", settings={**settings, **switch})
        return {entry["id"] for entry in catalog}

    assert offered(ON) == {"geo", "chart"} and offered(OFF) == {"chart"}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
