#!/usr/bin/env python3
# test_plugin_invocation_shape_only_parameters.py
"""
Functional test for arguments that a plugin call's log records hold by shape only.
Version: 1.0.348
Implemented in: 1.0.348

This test ensures that an argument a plugin marks as shape-only reaches the function and the call's
saved record, and that no log record or console line holds its value, however the call ends and
however the argument is passed. Other arguments are recorded as before.
"""

import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))

from semantic_kernel_plugins import plugin_invocation_logger as logger_module  # noqa: E402

AREA = "[-122.501, 47.503, -122.201, 47.703]"


class Example:
    @logger_module.plugin_function_logger("Example", shape_only_parameters=("area_json",))
    def search(self, collection, area_json, fail=False):
        if fail:
            raise RuntimeError("search failed")
        return {"collection": collection, "characters": len(area_json)}

    @logger_module.plugin_function_logger("Example", shape_only_parameters=("area_json",))
    async def search_later(self, collection, area_json):
        return {"collection": collection}

    @logger_module.plugin_function_logger("Example")
    def plain(self, area_json):
        return {"ok": True}


@pytest.fixture
def records(monkeypatch):
    logged = []
    monkeypatch.setattr(logger_module, "log_event", lambda *args, **kwargs: logged.append((args, kwargs)))
    monkeypatch.setattr(logger_module, "debug_print", lambda *args, **kwargs: logged.append((args, kwargs)))
    monkeypatch.setattr(logger_module, "_resolve_invocation_context", lambda *_args: ("user-1", "conversation-1"))
    logger_module.get_plugin_logger().clear_history()
    yield logged
    logger_module.get_plugin_logger().clear_history()


@pytest.mark.parametrize("call", [
    lambda plugin: plugin.search(collection="s2", area_json=AREA),
    lambda plugin: plugin.search("s2", AREA),
    lambda plugin: asyncio.run(plugin.search_later(collection="s2", area_json=AREA)),
], ids=["named", "positional", "async"])
def test_the_value_is_saved_with_the_call_and_never_logged(records, capsys, call):
    call(Example())
    invocation = logger_module.get_plugin_logger().get_recent_invocations(1)[0]
    assert AREA in invocation.parameters.values() and AREA in invocation.to_safe_dict()["parameters"].values()
    assert records and "s2" in repr(records)
    assert "47.503" not in repr(records) and "47.503" not in capsys.readouterr().out
    assert f"'length': {len(AREA)}" in repr(records)


def test_a_failed_call_does_not_log_it_either(records):
    with pytest.raises(RuntimeError):
        Example().search(collection="s2", area_json=AREA, fail=True)
    assert "search failed" in repr(records) and "47.503" not in repr(records)


def test_an_unmarked_argument_is_recorded_as_before(records):
    Example().plain(area_json=AREA)
    assert "47.503" in repr(records)


def test_the_imagery_search_marks_its_area_and_filters():
    source = (ROOT / "application" / "single_app" / "semantic_kernel_plugins" / "planetary_computer_plugin.py").read_text("utf-8")
    assert '@plugin_function_logger("PlanetaryComputerPlugin", shape_only_parameters=("area_json", "filters_json"))' in source


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
