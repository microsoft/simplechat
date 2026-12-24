#!/usr/bin/env python3
# test_map_layer_contract.py
"""
Functional test for the map layer contract.
Version: 1.0.368
Implemented in: 1.0.368

This test ensures that SimpleChat and the map server hold the same layer contract, that it accepts and refuses the
layers in the shared case file, and that no layer can carry an address.
"""

import copy
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_CONTRACT = REPO_ROOT / "application" / "single_app" / "map_layer_contract.py"
MAP_SERVER_CONTRACT = REPO_ROOT / "application" / "external_apps" / "map_server" / "mapserver" / "map_layer_contract.py"
CASES = json.loads(
    (REPO_ROOT / "functional_tests" / "test_support" / "map_layer_contract_cases.json").read_text(encoding="utf-8")
)


def _load_contract():
    spec = importlib.util.spec_from_file_location("map_layer_contract_under_test", APP_CONTRACT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


contract = _load_contract()


def _names(cases):
    return [case["name"] for case in cases]


def test_simplechat_and_the_map_server_hold_the_same_contract():
    # The two deploy separately, so each has its own copy. Text mode ignores a checkout's line endings.
    assert APP_CONTRACT.read_text(encoding="utf-8") == MAP_SERVER_CONTRACT.read_text(encoding="utf-8")


@pytest.mark.parametrize("case", CASES["accepted"], ids=_names(CASES["accepted"]))
def test_accepted_layers_come_back_unchanged(case):
    given = copy.deepcopy(case["layer"])
    assert contract.normalize_layer(case["layer"]) == given
    assert case["layer"] == given, "the caller's layer must not be changed"


@pytest.mark.parametrize("case", CASES["refused"], ids=_names(CASES["refused"]))
def test_refused_layers_name_the_problem(case):
    with pytest.raises(contract.LayerContractError) as refused:
        contract.normalize_layer(case["layer"])
    assert str(refused.value)
    assert "evil.example" not in str(refused.value), "a refusal never repeats an address it was given"


def test_values_that_are_not_layers_are_refused():
    for value in (None, [], "layer", 5, {}):
        with pytest.raises(contract.LayerContractError):
            contract.normalize_layer(value)
    layer = copy.deepcopy(CASES["accepted"][0]["layer"])
    for number in (float("nan"), float("inf")):
        with pytest.raises(contract.LayerContractError):
            contract.normalize_layer({**layer, "opacity": number})


def test_defaults_and_stored_forms():
    layer = CASES["accepted"][0]["layer"]
    least = contract.normalize_layer({name: layer[name] for name in ("title", "source", "bounds")})
    assert (least["min_zoom"], least["max_zoom"], least["opacity"], least["visible"]) == (0, 22, 1, True)
    assert (least["order"], least["attribution"], least["legend"]) == (None, "", None)
    assert not any(name in least for name in contract.DATE_FIELDS)

    stored = contract.normalize_layer({
        **layer,
        "title": "  Two\n lines ",
        "acquired_at": "2026-08-24T11:59:11.024000-07:00",
        "bounds": [-123.00000049, 46.86, -121.53, 47.85],
        "opacity": 0.3333,
    })
    assert stored["title"] == "Two lines"
    assert stored["acquired_at"] == "2026-08-24T18:59:11Z"
    assert (stored["bounds"][0], stored["opacity"]) == (-123.0, 0.33)


def test_only_how_a_layer_is_shown_can_change():
    layers = {case["layer"]["kind"]: case["layer"] for case in reversed(CASES["accepted"])}
    assert set(layers) == set(contract.LAYER_KINDS)
    for kind, layer in layers.items():
        assert contract.normalize_layer_changes({"opacity": 0.5, "visible": False}, kind) == {"opacity": 0.5, "visible": False}
        for name in contract.LAYER_FIELDS:
            if name not in contract.CHANGEABLE_FIELDS[kind]:
                with pytest.raises(contract.LayerContractError):
                    contract.normalize_layer_changes({name: layer.get(name)}, kind)
        for changes in ({}, None, {"opacity": 2}, {"title": ""}, {"order": None}):
            with pytest.raises(contract.LayerContractError):
                contract.normalize_layer_changes(changes, kind)


def test_a_data_layer_can_be_colored_and_labeled_again():
    colored = next(case["layer"] for case in CASES["accepted"] if case["name"] == "data layer colored by number")
    changes = {"style": colored["style"], "label_property": None}
    assert contract.normalize_layer_changes(changes, "vector") == changes
    # What the style leaves out has a stated default, so a stored style always names everything it draws.
    assert contract.normalize_vector_style({"color": "#ABCDEF"}) == {
        "color": "#abcdef", "fill_opacity": 0.25, "line_width": 2, "color_by": None,
    }


def test_no_source_value_can_hold_an_address():
    for name in ("SOURCE_ID_PATTERN", "RENDER_PATTERN", "LAYER_ID_PATTERN", "LAYER_KEY_PATTERN"):
        pattern = getattr(contract, name)
        for value in ("https://a.example", "//a.example", "a/b", "a:b", "a?b", "a#b", "a%2Fb", "..", "", "a\n", "a@b"):
            assert pattern.fullmatch(value) is None, (name, value)


def test_the_browser_reads_layers_by_the_same_rules():
    script = Path(__file__).with_name("test_v2_map_layers_logic.mjs")
    subprocess.run(["node", str(script)], check=True)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
