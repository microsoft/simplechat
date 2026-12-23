#!/usr/bin/env python3
# test_map_operations.py
"""
Functional test for typed map operations.
Version: 1.0.383
Implemented in: 1.0.383

This test ensures that SimpleChat and the map server hold the same list of operations, that the list accepts and
refuses the operations in the shared case file, and that the map server applies one instruction as one version of
the map or changes nothing and says which operations are at fault.
"""

import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).resolve().parent))

from test_support.map_server_harness import MAP_SERVER_ROOT, REPO_ROOT, actor_headers, create_map, make_client, make_settings
from test_support.shared_map_harness import PERSONAL_CONVERSATION, map_action, reset_state, shared_map_modules, ClientSession

from mapserver import validation

APP_OPERATIONS = REPO_ROOT / "application" / "single_app" / "map_operations.py"
MAP_SERVER_OPERATIONS = MAP_SERVER_ROOT / "mapserver" / "map_operations.py"
SUPPORT = REPO_ROOT / "functional_tests" / "test_support"
CASES = json.loads((SUPPORT / "map_operation_cases.json").read_text(encoding="utf-8"))
LAYER = json.loads((SUPPORT / "map_layer_contract_cases.json").read_text(encoding="utf-8"))["accepted"][0]["layer"]
HEADERS = actor_headers()
HERE = {"type": "Point", "coordinates": [-122.33, 47.6]}


def _load_operations():
    spec = importlib.util.spec_from_file_location("map_operations_under_test", APP_OPERATIONS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ops = _load_operations()


def _names(cases):
    return [case["name"] for case in cases]


def place(label, **fields):
    return {"type": "add_feature", "geometry": HERE, "label": label, **fields}


def apply(client, map_id, operations, *, headers=HEADERS, if_match="", **body):
    extra = {"If-Match": if_match} if if_match else {}
    return client.post(f"/v1/maps/{map_id}:apply", json={"operations": operations, **body}, headers={**headers, **extra})


def applied(client, map_id, operations, **body):
    response = apply(client, map_id, operations, **body)
    assert response.status_code == 200, response.text
    return response.json()


def get(client, map_id, path="", **params):
    response = client.get(f"/v1/maps/{map_id}{path}", params=params, headers=HEADERS)
    assert response.status_code == 200, response.text
    return response.json()


def add_layers(client, map_id, count):
    ids = []
    for number in range(count):
        layer = copy.deepcopy(LAYER)
        layer["source"]["item"] = f"scene-{number}"
        layer.pop("order", None)
        response = client.post(f"/v1/maps/{map_id}/layers", json={"layer": layer}, headers=HEADERS)
        assert response.status_code == 201, response.text
        ids.append(response.json()["layer"]["id"])
    return ids


# --- The list itself ------------------------------------------------------------------------------


def test_simplechat_and_the_map_server_hold_the_same_list():
    # The two deploy separately, so each has its own copy. Text mode ignores a checkout's line endings.
    assert APP_OPERATIONS.read_text(encoding="utf-8") == MAP_SERVER_OPERATIONS.read_text(encoding="utf-8")


def test_the_limits_are_the_map_servers_own():
    for name in (
        "LABEL_MAX", "DESCRIPTION_MAX", "CATEGORY_MAX", "FIELD_LIMIT", "FIELD_LABEL_MAX", "FIELD_VALUE_MAX", "REASON_MAX",
        "PHASE_NAME_MAX", "PHASE_DESCRIPTION_MAX", "SOURCE_SYSTEM_MAX", "SOURCE_RECORD_MAX", "OBSERVED_AT_MAX",
        "MAX_VERTICES", "MIN_LINE_WIDTH", "MAX_LINE_WIDTH",
    ):
        assert getattr(ops, name) == getattr(validation, name), name


@pytest.mark.parametrize("case", CASES["accepted"], ids=_names(CASES["accepted"]))
def test_accepted_operations_come_back_unchanged(case):
    given = copy.deepcopy(case["operation"])
    assert ops.normalize_operations([case["operation"]]) == ([given], [])
    assert case["operation"] == given, "the caller's operation must not be changed"


@pytest.mark.parametrize("case", CASES["refused"], ids=_names(CASES["refused"]))
def test_refused_operations_say_what_is_wrong(case):
    operations, findings = ops.normalize_operations([case["operation"]])
    assert operations == [] and len(findings) == 1
    problem = findings[0]
    assert (problem["index"], problem["code"], problem["field"]) == (0, case["code"], case["field"]), problem
    assert problem["code"] in ops.FINDING_CODES and problem["message"]
    assert "evil.example" not in problem["message"], "a refusal never repeats an address it was given"


def test_every_operation_has_an_accepted_and_a_refused_case():
    assert {case["operation"]["type"] for case in CASES["accepted"]} == set(ops.OPERATION_TYPES)
    # Nothing in the list reaches another map, a title, a link, a version, or an imagery source.
    assert not {"restore", "undo", "add_layer", "update_map", "link_conversation", "archive"} & set(ops.OPERATION_TYPES)


def test_all_problems_in_a_list_are_reported_together():
    good = place("Good")
    operations, findings = ops.normalize_operations([good, {"type": "nope"}, place("x" * 200), good])
    assert len(operations) == 2
    assert [(item["index"], item["code"]) for item in findings] == [(1, ops.UNKNOWN_OPERATION), (2, ops.OUT_OF_RANGE)]
    for raw, code in ((None, ops.MISSING_FIELD), ([], ops.MISSING_FIELD), ([good] * (ops.MAX_OPERATIONS + 1), ops.LIMIT)):
        operations, findings = ops.normalize_operations(raw)
        assert operations == [] and [(item["index"], item["code"]) for item in findings] == [(None, code)]


# --- The map server -------------------------------------------------------------------------------


def test_one_instruction_is_one_version_and_one_change():
    with make_client() as client:
        map_id = create_map(client, HEADERS)
        applied(client, map_id, [place("Old pier"), place("Lighthouse")])
        first, second = add_layers(client, map_id, 2)
        before = get(client, map_id, "/snapshot")

        result = applied(client, map_id, [
            {"type": "start_phase", "name": "Recovery"},
            place("Ferry terminal", category="Transport"),
            {"type": "update_feature", "feature_id": "F-0001", "changes": {"label": "New pier"}},
            {"type": "retract_feature", "feature_id": "F-0002", "reason": "Closed"},
            {"type": "set_basemap", "basemap": "microsoft.imagery"},
            {"type": "set_layer_opacity", "layer_id": first, "opacity": 0.4},
            {"type": "reorder_layers", "order": [second, first]},
            {"type": "rename_phase", "phase_id": "P1", "name": "Before"},
        ], note="Start recovery\nand tidy up", origin="ask_ai")

        assert result["version"] == before["version"] + 1
        assert [item["id"] for item in result["added"]] == ["F-0003"]
        assert [item["id"] for item in result["updated"]] == ["F-0001"]
        assert [item["id"] for item in result["retracted"]] == ["F-0002"]
        assert (result["phase"]["id"], result["basemap"]) == ("P2", "microsoft.imagery")

        after = get(client, map_id, "/snapshot")
        assert {marker["label"]: marker["phase_id"] for marker in after["markers"]} == {"New pier": "P1", "Ferry terminal": "P2"}
        assert [(layer["id"], layer["opacity"]) for layer in after["layers"]] == [(second, LAYER["opacity"]), (first, 0.4)]
        assert [phase["name"] for phase in after["phases"]] == ["Before", "Recovery"]

        change = get(client, map_id, "/changes", since_version=before["version"])["items"]
        assert len(change) == 1
        change = change[0]
        assert (change["action"], change["origin"], change["note"]) == ("apply_operations", "ask_ai", "Start recovery and tidy up")
        assert (change["added"], change["updated"], change["retracted"]) == (["F-0003"], ["F-0001"], ["F-0002"])
        assert set(change["layers_updated"]) == {first, second}
        assert get(client, map_id, "/changes")["items"][0]["origin"] == ""

        # The version before it still shows what it showed, phase names aside: those are not kept per version.
        earlier = get(client, map_id, "/snapshot", as_of_version=before["version"])
        for name in ("layers", "tileset_id"):
            assert earlier[name] == before[name], name
        without_phase = [[{k: v for k, v in item.items() if k != "phase_name"} for item in shot["markers"]] for shot in (earlier, before)]
        assert without_phase[0] == without_phase[1]


def test_steps_on_one_feature_leave_one_earlier_state():
    with make_client() as client:
        map_id = create_map(client, HEADERS)
        applied(client, map_id, [place("Pier")])
        applied(client, map_id, [
            {"type": "update_feature", "feature_id": "F-0001", "changes": {"label": "Pier 1"}},
            {"type": "update_feature", "feature_id": "F-0001", "changes": {"description": "Open"}},
            {"type": "retract_feature", "feature_id": "F-0001", "reason": "Closed"},
        ])
        feature = get(client, map_id, "/features", status="all")["items"][0]
        assert (feature["label"], feature["description"], feature["revision"], feature["status"]) == ("Pier 1", "Open", 2, "retracted")
        assert get(client, map_id, "/snapshot")["markers"] == []
        assert get(client, map_id, "/snapshot", as_of_version=2)["markers"][0]["label"] == "Pier"
        assert get(client, map_id)["counts"] == {"active": 0, "retracted": 1, "point": 0, "path": 0, "area": 0}


def test_a_list_with_a_problem_changes_nothing():
    with make_client() as client:
        map_id = create_map(client, HEADERS)
        applied(client, map_id, [place("Pier", source={"system": "records", "record_id": "R-1"}), place("Gone")])
        applied(client, map_id, [{"type": "retract_feature", "feature_id": "F-0002", "reason": "Closed"}])
        [layer_id] = add_layers(client, map_id, 1)
        before = (get(client, map_id), get(client, map_id, "/snapshot"))

        response = apply(client, map_id, [
            place("Fine"),
            {"type": "update_feature", "feature_id": "F-0404", "changes": {"label": "x"}},
            {"type": "update_feature", "feature_id": "F-0002", "changes": {"label": "x"}},
            place("Again", source={"system": "records", "record_id": "R-1"}),
            {"type": "set_basemap", "basemap": "microsoft.traffic"},
            {"type": "set_layer_visibility", "layer_id": "L-0404", "visible": False},
            {"type": "reorder_layers", "order": [layer_id, "L-0404"]},
            {"type": "rename_phase", "phase_id": "P9", "name": "x"},
            {"type": "update_feature", "feature_id": "F-0001", "changes": {"style": {"line_width": 4}}},
            {"type": "update_feature", "feature_id": "F-0001", "changes": {"geometry": {"type": "LineString", "coordinates": [[0, 0], [1, 1]]}}},
        ])
        assert response.status_code == 422 and response.json()["error"] == "operations_refused", response.text
        found = [(item["index"], item["code"], item["field"]) for item in response.json()["details"]]
        assert found == [
            (1, "not_on_map", "feature_id"), (2, "not_active", "feature_id"), (3, "already_on_map", "source"),
            (4, "not_available", "basemap"), (5, "not_on_map", "layer_id"), (6, "invalid_value", ""),
            (7, "not_on_map", "phase_id"), (8, "invalid_value", "style"), (9, "invalid_value", ""),
        ]
        assert (get(client, map_id), get(client, map_id, "/snapshot")) == before


def test_limits_and_unchanged_lists():
    with make_client(make_settings(max_active_features=2)) as client:
        map_id = create_map(client, HEADERS)
        full = apply(client, map_id, [place("One"), place("Two"), place("Three")])
        assert [(item["index"], item["code"]) for item in full.json()["details"]] == [(2, "limit")]
        # Room made by an earlier step in the same list counts.
        applied(client, map_id, [place("One"), place("Two")])
        applied(client, map_id, [{"type": "retract_feature", "feature_id": "F-0001", "reason": "Closed"}, place("Three")])

        same = applied(client, map_id, [{"type": "update_feature", "feature_id": "F-0002", "changes": {"label": "Two"}}])
        assert same["unchanged"] is True and same["change_id"] is None and same["version"] == 3

    # Forty updates and 32 layers in a new order need more than one batch holds.
    with make_client(make_settings(max_layers=12)) as client:
        map_id = create_map(client, HEADERS)
        applied(client, map_id, [place(f"Place {number}") for number in range(40)])
        layers = add_layers(client, map_id, 12)
        version = get(client, map_id)["version"]
        updates = [{"type": "update_feature", "feature_id": f"F-{n:04d}", "changes": {"label": f"New {n}"}} for n in range(1, 40)]
        refused = apply(client, map_id, [*updates, {"type": "reorder_layers", "order": layers[::-1]}])
        assert refused.status_code == 422 and [item["code"] for item in refused.json()["details"]] == ["limit"]
        assert get(client, map_id)["version"] == version


def test_applying_follows_the_maps_own_access_rules():
    with make_client() as client:
        map_id = create_map(client, HEADERS)
        change = [place("Pier")]
        for headers, status, code in (
            (actor_headers(access="read"), 403, "read_only"),
            (actor_headers(via="share"), 403, "read_only"),
            (actor_headers(scope="group:team-2"), 404, "map_not_found"),
        ):
            response = apply(client, map_id, change, headers=headers)
            assert (response.status_code, response.json()["error"]) == (status, code), response.text
        etag = get(client, map_id)["etag"]
        assert apply(client, map_id, change, if_match=etag).status_code == 200
        assert apply(client, map_id, change, if_match=etag).status_code == 412
        assert apply(client, map_id, change, origin="somewhere").status_code == 400

        assert client.post(f"/v1/maps/{map_id}:archive", headers=HEADERS).status_code == 200
        archived = apply(client, map_id, change)
        assert (archived.status_code, archived.json()["error"]) == (409, "map_archived")


# --- SimpleChat's client --------------------------------------------------------------------------


def test_the_client_sends_only_checked_operations_and_keeps_the_findings():
    reset_state()
    with make_client() as test_client, shared_map_modules() as modules:
        session = ClientSession(test_client)
        action = map_action(modules, session)
        map_id = action.open_map(title="Harbour")["shared_map"]["map_id"]
        client, actor = action._shared_map_client(), action._shared_map_actor()
        assert actor.conversation_id == PERSONAL_CONVERSATION

        applied_once = client.apply_operations(actor, map_id, [place("Pier")], note="Add the pier", origin="ask_ai")
        assert [item["label"] for item in applied_once["added"]] == ["Pier"]

        errors = modules.functions_shared_maps.SharedMapError
        requests_before = session.requests
        with pytest.raises(errors) as refused:
            client.apply_operations(actor, map_id, [{"type": "restore", "to_version": 1}])
        assert (refused.value.status, refused.value.code) == (422, "operations_refused")
        assert [item["code"] for item in refused.value.findings] == ["unknown_operation"]
        assert session.requests == requests_before, "a list that breaks the contract is never sent"

        with pytest.raises(errors) as refused:
            client.apply_operations(actor, map_id, [{"type": "retract_feature", "feature_id": "F-0404", "reason": "x"}])
        assert [(item["index"], item["code"]) for item in refused.value.findings] == [(0, "not_on_map")]

        class OlderServer:
            def get(self, base_url):
                return (0, 4, 0)

        client._versions = OlderServer()
        with pytest.raises(errors) as refused:
            client.apply_operations(actor, map_id, [place("Pier 2")])
        assert (refused.value.status, refused.value.code) == (503, "map_server_outdated")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
