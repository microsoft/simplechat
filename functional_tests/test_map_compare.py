#!/usr/bin/env python3
# test_map_compare.py
"""
Functional test for comparing two imagery layers of a map.
Version: 1.0.471
Implemented in: 1.0.471

This test ensures that an agent can open a comparison of two layers that are on the shared map and changes nothing by
doing so, that a layer that isn't on the map is refused, that the admin switch withholds the function, and that a map in
an answer names the two layers it opens comparing.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_map_layer_functions import APP_DIR, inline, parcels_store, reference, world  # noqa: E402,F401
from test_support.shared_map_harness import STATE  # noqa: E402

import planetary_computer_settings as rules  # noqa: E402


def two_layers(world):  # noqa: F811
    world.action.open_map(title="Fire season")
    world.action.add_map_layer(json.dumps(reference(world, title="Before")))
    world.action.add_map_layer(json.dumps(reference(world, items=("S2C_TWO",), title="After")))


def test_a_comparison_names_two_layers_and_changes_nothing(world):  # noqa: F811
    two_layers(world)
    before = world.action.get_map_summary()
    result = world.action.compare_map_layers("L-0001", "L-0002")
    assert result["success"] is True, result
    assert result["compare"] == {"left": "L-0001", "right": "L-0002"}
    assert "compare" not in result["shared_map"], "A saved citation keeps only so many entries of one object."
    assert (result["shared_map"]["action"], result["shared_map"]["version"]) == ("compare_layers", before["version"])
    assert result["shared_map"]["labels"] == ["Before", "After"] and '"Before" on the left' in result["summary"]
    assert "layer_changes" not in result
    after = world.action.get_map_summary()
    assert after == before


@pytest.mark.parametrize("left,right,error_type,said", [
    ("L-0001", "L-0009", "layer_not_on_map", "L-0009. The map's imagery layers are: L-0001, L-0002"),
    ("", "L-0002", "layer_not_on_map", "(empty)"),
    ("L-0001", "L-0001", "same_layer", "two different layers"),
])
def test_only_layers_on_the_map_can_be_compared(world, left, right, error_type, said):  # noqa: F811
    two_layers(world)
    result = world.action.compare_map_layers(left, right)
    assert result["success"] is False and result["error_type"] == error_type and said in result["error"], result


def test_a_removed_layer_is_no_longer_on_the_map(world):  # noqa: F811
    two_layers(world)
    world.action.remove_map_layer("L-0001", "Cloudy")
    result = world.action.compare_map_layers("L-0001", "L-0002")
    assert result["error_type"] == "layer_not_on_map"


def test_a_data_layer_cannot_be_compared(world, inline):  # noqa: F811
    two_layers(world)
    STATE["settings"].update({"enable_map_data_layers": True, "enable_enhanced_citations": True})
    STATE["map_files"]["doc-1"] = (parcels_store(), "parcels.geojson", "group")
    added = world.action.add_document_features_to_map("doc-1", layer="parcels")
    assert added["success"] is True, added
    refused = world.action.compare_map_layers("L-0001", "L-0003")
    assert refused["error_type"] == "layer_not_on_map" and "Not an imagery layer" in refused["error"], refused

    files = json.dumps([{"document_id": "doc-1", "layer": "parcels"}])
    one = inline.plugin.create_map_visualization(
        "Fire", layers_json=json.dumps([reference(world)]), data_layers_json=files, compare_json='{"left": 1, "right": 2}',
    )
    assert one["success"] is False and one["error_type"] == "validation", one


def test_the_switch_is_on_until_an_admin_turns_it_off(world):  # noqa: F811
    two_layers(world)
    offered = world.modules.functions_shared_map_action.shared_map_functions
    names = offered()
    assert "compare_map_layers" in names
    for change in ({"enable_map_compare": False}, {"enable_map_compare": True, "enable_map_raster_layers": False}):
        STATE["settings"].update({"enable_map_raster_layers": True, **change})
        names = offered()
        assert "compare_map_layers" not in names
        result = world.action.compare_map_layers("L-0001", "L-0002")
        assert result["error_type"] == "compare_off"
    assert rules.is_map_compare_enabled({"enable_map_raster_layers": True})
    assert not rules.is_map_compare_enabled({}) and not rules.is_map_compare_enabled(None)
    assert "'enable_map_compare': True" in (APP_DIR / "functions_settings.py").read_text(encoding="utf-8")


def test_a_map_in_an_answer_opens_comparing_two_of_its_layers(world, inline):  # noqa: F811
    layers = json.dumps([reference(world), reference(world, items=("S2C_TWO",))])
    result = inline.plugin.create_map_visualization("Fire", layers_json=layers, compare_json='{"left": 2, "right": 1}')
    assert result["success"] is True, result
    assert result["map_payload"]["compare"] == {"left": "L-0002", "right": "L-0001"}
    plain = inline.plugin.create_map_visualization("Fire", layers_json=layers)
    assert "compare" not in plain["map_payload"]
    assert "compare_map_layers" in inline.plugin.READ_ONLY_FUNCTIONS

    message = {"role": "assistant", "content": "", "agent_citations": [{"function_result": json.dumps(result)}]}
    shown = inline.maps.refresh_azure_maps_message_citations([message], "colleague")[0]
    assert json.loads(shown["agent_citations"][0]["function_result"])["map_payload"]["compare"] == {"left": "L-0002", "right": "L-0001"}


@pytest.mark.parametrize("asked", [
    '{"left": 1}', '{"left": 1, "right": 1}', '{"left": 0, "right": 1}', '{"left": 1, "right": 3}',
    '{"left": true, "right": 2}', '{"left": "L-0001", "right": "L-0002"}', '{"left": 1, "right": 2, "url": "x"}', "[1, 2]", "nonsense",
])
def test_a_comparison_that_names_no_two_layers_is_refused(world, inline, asked):  # noqa: F811
    layers = json.dumps([reference(world), reference(world, items=("S2C_TWO",))])
    result = inline.plugin.create_map_visualization("Fire", layers_json=layers, compare_json=asked)
    assert result["success"] is False and result["error_type"] == "validation", result


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
