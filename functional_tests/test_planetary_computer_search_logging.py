#!/usr/bin/env python3
# test_planetary_computer_search_logging.py
"""
Functional test for what an imagery search leaves in the logs.
Version: 1.0.468
Implemented in: 1.0.364

This test ensures that the area and filters of an imagery search reach the conversation's record of
the call, and that no log record or console line holds them, whether the search works or fails and
however the arguments are passed.
"""

import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))
sys.path.insert(0, str(ROOT / "functional_tests"))

from semantic_kernel_plugins import plugin_invocation_logger as logger_module  # noqa: E402
from test_support.raster_layer_stub import raster_layers_stub  # noqa: E402

AREA = "[-122.501, 47.503, -122.201, 47.703]"
FILTERS = '{"platform": {"eq": "synthetic-platform"}}'
HELD = ("47.503", "synthetic-platform")


@pytest.fixture
def search(monkeypatch):
    settings = types.ModuleType("functions_settings")
    settings.get_settings = lambda *_args, **_kwargs: {"enable_planetary_computer_action": True}
    monkeypatch.setitem(sys.modules, "functions_settings", settings)
    monkeypatch.setitem(sys.modules, "functions_raster_layers", raster_layers_stub())
    monkeypatch.delitem(sys.modules, "semantic_kernel_plugins.planetary_computer_plugin", raising=False)
    from semantic_kernel_plugins import planetary_computer_plugin as module

    logged, state = [], {"error": None}

    def answer(_self, *_args, **_kwargs):
        if state["error"]:
            raise state["error"]
        return {"success": True, "scenes": []}

    for name in ("log_event", "debug_print"):
        monkeypatch.setattr(logger_module, name, lambda *args, **kwargs: logged.append((args, kwargs)))
    monkeypatch.setattr(logger_module, "_resolve_invocation_context", lambda *_args: ("user-1", "conversation-1"))
    monkeypatch.setattr(module.PlanetaryComputerPlugin, "_answer", answer)
    logger_module.get_plugin_logger().clear_history()
    plugin = module.PlanetaryComputerPlugin({"name": "imagery", "type": "planetary_computer", "additionalFields": {}})
    yield plugin.search_scenes, logged, state
    logger_module.get_plugin_logger().clear_history()
    sys.modules.pop("semantic_kernel_plugins.planetary_computer_plugin", None)


def _assert_held_back(logged, capsys):
    text = repr(logged) + capsys.readouterr().out
    assert "search_scenes" in text
    for value in HELD:
        assert value not in text, value


@pytest.mark.parametrize("named", [True, False], ids=["named", "positional"])
def test_a_search_is_recorded_with_its_area_and_logged_without_it(search, capsys, named):
    search_scenes, logged, _state = search
    if named:
        search_scenes(collection_id="sentinel-2-l2a", area_json=AREA, filters_json=FILTERS)
    else:
        search_scenes("sentinel-2-l2a", AREA, "", "", "", FILTERS)
    recorded = logger_module.get_plugin_logger().get_recent_invocations(1)[0]
    assert {AREA, FILTERS} <= set(recorded.parameters.values())
    _assert_held_back(logged, capsys)


def test_a_failed_search_does_not_log_them_in_its_error(search, capsys):
    search_scenes, logged, state = search
    state["error"] = RuntimeError(f"could not search {AREA} with {FILTERS}")
    with pytest.raises(RuntimeError):
        search_scenes(collection_id="sentinel-2-l2a", area_json=AREA, filters_json=FILTERS)
    _assert_held_back(logged, capsys)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
