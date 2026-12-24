#!/usr/bin/env python3
# test_map_hidden_layers.py
"""
Functional test for map layers a person may not see.
Version: 1.0.480
Implemented in: 1.0.480

A layer drawn from an uploaded GeoTIFF is only for people who can open the file. This test ensures that everyone
else is told how many such layers a map has and nothing more: that its title, file and place are in no answer of
the shared map routes, no saved map in an answer, no agent result, nothing Ask AI's model is sent, no search text
and no exported file. The routes, map modules and map server are the real ones, in memory; only the check on the
document is a stand-in, which test_geotiff_map_layers.py covers.
"""

import ast
import json
import logging
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "functional_tests"))

from test_map_assist import world as ask_ai_world  # noqa: E402
from test_support.shared_map_browser import browser  # noqa: E402
from test_support.shared_map_harness import GROUP_CONVERSATION, STATE, map_action, points  # noqa: E402

SECRET, FILE_ID = "Unreleased survey", "doc-secret"
WEST, NORTH = 11.375, 48.125
CASES = json.loads((ROOT / "functional_tests/test_support/map_layer_contract_cases.json").read_text(encoding="utf-8"))
QUERY = {"conversation_id": GROUP_CONVERSATION}


def catalog_layer(title="Open imagery"):
    layer = next(case["layer"] for case in CASES["accepted"] if case["layer"].get("source", {}).get("type") == "planetary_computer")
    # Without a place of its own, each layer added goes on top.
    return {**{name: value for name, value in layer.items() if name != "order"}, "title": title}


def secret_layer(title=SECRET):
    return {
        "title": title, "bounds": [WEST, 48.0, 11.625, NORTH], "min_zoom": 0, "max_zoom": 14, "attribution": "Uploaded file",
        "source": {"type": "uploaded_raster", "document_id": FILE_ID, "document_scope": "group", "render": "viridis", "bands": [1]},
    }


def allow(*people):
    sys.modules["functions_raster_layers"].readers = set(people)


def assert_unnamed(answer):
    text = answer if isinstance(answer, str) else json.dumps(answer)
    for told in (SECRET, FILE_ID, str(WEST), str(NORTH)):
        assert told not in text, f"{told} is in {text[:2000]}"


class Shared:
    """A group's map with one layer for everyone and one only user-1 may see."""

    def __init__(self, modules, session, client, *, places=2):
        self.modules, self.client = modules, client
        allow("user-1")
        STATE["settings"].update(enable_map_raster_layers=True, enable_map_compare=True)
        STATE["identity"] = ("user-1", GROUP_CONVERSATION)
        self.action = map_action(modules, session)
        self.map_id = self.action.open_map(title="Harbour")["shared_map"]["map_id"]
        if places:
            added = self.action.add_to_map(features_json=json.dumps(points(places)))
            assert added["success"] is True
        self.server = modules.functions_map_artifacts.MapServerClient(modules.functions_shared_maps.require_shared_map_server_config())
        self.actor = modules.functions_shared_maps.resolve_map_actor("user-1", GROUP_CONVERSATION)
        self.open_id = self.server.add_layer(self.actor, self.map_id, catalog_layer())["layer"]["id"]
        self.secret_id = self.server.add_layer(self.actor, self.map_id, secret_layer())["layer"]["id"]

    def get(self, what, user_id, **query):
        STATE["signed_in"] = user_id
        response = self.client.get(f"/api/shared-maps/{self.map_id}/{what}", query_string={**QUERY, **query})
        assert response.status_code == 200, response.get_data(as_text=True)
        return response


@pytest.fixture
def shared():
    with browser() as (modules, session, client):
        yield Shared(modules, session, client)


def test_a_shared_map_gives_only_the_number_of_hidden_layers(shared):
    seen = shared.get("snapshot", "user-1").get_json()
    assert [layer["title"] for layer in seen["layers"]] == ["Open imagery", SECRET] and "hidden_layer_count" not in seen
    other = shared.get("snapshot", "user-2").get_json()
    assert [layer["title"] for layer in other["layers"]] == ["Open imagery"] and other["hidden_layer_count"] == 1
    assert other["layers"][0]["tile_token"]
    assert_unnamed(other)
    allow("user-1", "user-2")
    assert "hidden_layer_count" not in shared.get("snapshot", "user-2").get_json()


def test_an_earlier_version_counts_the_layers_it_had(shared):
    latest = shared.get("snapshot", "user-2").get_json()["version"]
    before = shared.get("snapshot", "user-2", as_of_version=latest - 1).get_json()
    assert "hidden_layer_count" not in before and len(before["layers"]) == 1


def test_a_map_with_no_places_does_not_open_on_a_hidden_layer():
    with browser() as (modules, session, client):
        shared = Shared(modules, session, client, places=0)
        shared.server.remove_layer(shared.actor, shared.map_id, shared.open_id, "not needed")
        assert shared.get("snapshot", "user-1").get_json()["view"]["center"][0] == pytest.approx(11.5)
        other = shared.get("snapshot", "user-2").get_json()
        assert "view" not in other and (other["layers"], other["hidden_layer_count"]) == ([], 1)
        assert_unnamed(other)


def test_the_change_list_names_no_hidden_layer_even_after_it_is_removed(shared):
    shared.server.update_layer(shared.actor, shared.map_id, shared.secret_id, {"opacity": 0.5})
    shared.server.remove_layer(shared.actor, shared.map_id, shared.secret_id, f"{SECRET} is out of date")
    seen = shared.get("changes", "user-1").get_json()["items"]
    assert SECRET in json.dumps(seen) and "is out of date" in json.dumps(seen)
    other = shared.get("changes", "user-2").get_json()["items"]
    assert_unnamed(other)
    assert [item["version"] for item in other] == [item["version"] for item in seen], "every change is still listed"
    assert [item["labels"] for item in other if shared.open_id in item["layers_added"]] == [["Open imagery"]]
    places = [item for item in other if item["added"]]
    assert places and all(item["labels"] for item in places)


def test_an_undo_that_leaves_a_hidden_layer_alone_does_not_name_it(shared):
    access = shared.modules.functions_map_layer_access
    result = {"version": 9, "refused": [
        {"id": shared.secret_id, "kind": "layer", "label": SECRET, "code": "changed_since"},
        {"id": shared.open_id, "kind": "layer", "label": "Open imagery", "code": "changed_since"},
        {"id": "F-0001", "kind": "feature", "label": "Stop 0", "code": "changed_since"},
    ]}
    actor = shared.modules.functions_shared_maps.resolve_map_actor("user-2", GROUP_CONVERSATION)
    shown = access.visible_rewind(shared.server, actor, shared.map_id, result)
    assert [item["label"] for item in shown["refused"]] == ["Layer", "Open imagery", "Stop 0"]
    assert access.visible_rewind(shared.server, shared.actor, shared.map_id, result) == result


def test_an_older_map_server_cannot_vouch_for_a_removed_layer(shared):
    """It lists only the layers the map has, so a change to any other names nothing."""
    access = shared.modules.functions_map_layer_access

    class Older:
        def list_layers(self, actor, map_id, *, include_removed=False):
            return shared.server.list_layers(actor, map_id)

    changes = [{"labels": ["Gone"], "note": "why", "layers_removed": ["L-0009"]}, {"labels": ["Stop 0"], "note": "", "added": ["F-0001"]}]
    shown = access.visible_changes(Older(), shared.actor, shared.map_id, changes)
    assert shown == [{"labels": [], "note": "", "layers_removed": ["L-0009"]}, changes[1]]


def test_the_exported_file_counts_every_layer_and_names_none(shared):
    for user_id in ("user-1", "user-2"):
        exported = shared.get("export", user_id, format="geojson").get_data(as_text=True)
        assert json.loads(exported)["simplechat"]["left_out_layers"] == 2
        assert_unnamed(exported)


@pytest.mark.parametrize("file_format", ["geojson", "kml"])
def test_the_file_an_agent_saves_names_no_layer_either(shared, monkeypatch, file_format):
    saved = []

    def save(_action, _function, **options):
        saved.append(options)
        return {"file_name": options["file_name"], "artifact_message_id": "file-1"}

    monkeypatch.setattr(shared.modules.functions_shared_map_action, "save_action_file", save)
    STATE["identity"] = ("user-2", GROUP_CONVERSATION)
    result = shared.action.export_map(file_format=file_format)
    assert result["success"] is True, result
    assert_unnamed(result)
    text = saved[0]["content"].decode("utf-8")
    assert "Stop 0" in text and "Open imagery" not in text
    assert_unnamed(text)
    assert_unnamed({name: value for name, value in saved[0].items() if name != "content"})


def test_no_file_comes_from_a_map_server_that_would_name_the_layers(shared, monkeypatch):
    monkeypatch.setattr(shared.modules.functions_shared_maps.MapServerClient, "server_version", lambda _self: (0, 12, 0))
    refused = shared.action.export_map()
    assert refused["success"] is False and "updates the shared map server" in refused["error"]
    STATE["signed_in"] = "user-1"
    response = shared.client.get(f"/api/shared-maps/{shared.map_id}/export", query_string={**QUERY, "format": "geojson"})
    assert response.status_code == 503


def test_an_agent_learns_only_how_many_layers_are_hidden(shared):
    seen = shared.action.get_map_summary()
    assert SECRET in json.dumps(seen) and "hidden_layer_count" not in seen
    allow()
    told = shared.action.get_map_summary()
    assert told["hidden_layer_count"] == 1 and [layer["title"] for layer in told["layers"]] == ["Open imagery"]
    assert_unnamed(told)
    assert_unnamed(shared.action.compare_map_layers(shared.open_id, shared.secret_id))
    before = shared.server.get_map(shared.actor, shared.map_id)["version"]
    for refused in (
        shared.action.update_map_layer(shared.secret_id, '{"opacity": 0.2}'), shared.action.remove_map_layer(shared.secret_id, "gone"),
    ):
        assert refused["success"] is False and refused["error_type"] == "layer_not_visible"
        assert_unnamed(refused)
    assert shared.server.get_map(shared.actor, shared.map_id)["version"] == before


def test_ask_ai_is_not_told_about_a_hidden_layer_and_cannot_change_it():
    with ask_ai_world() as here:
        STATE["settings"].update(enable_map_raster_layers=True)
        maps = here.modules.functions_shared_maps
        server = here.modules.functions_map_artifacts.MapServerClient(maps.require_shared_map_server_config())
        actor = maps.resolve_map_actor("user-1", STATE["identity"][1])
        hidden = server.add_layer(actor, here.map_id, secret_layer())["layer"]["id"]
        answer = here.answer(
            "Remove every layer",
            {"operations": [{"type": "remove_layer", "layer_id": hidden, "reason": "asked"}], "reply": "Done."},
            {"reply": "There is a layer you can't see, so I left it."},
        )
        assert answer["version"] is None
        assert_unnamed(here.assistant.asked)
        assert '"layers_this_person_cannot_see":1' in here.assistant.asked[0][-1]["content"]
        assert len(server.list_layers(actor, here.map_id)["items"]) == 1


def test_a_hidden_layer_keeps_its_place_when_the_others_are_reordered():
    with ask_ai_world() as here:
        STATE["settings"].update(enable_map_raster_layers=True)
        maps = here.modules.functions_shared_maps
        server = here.modules.functions_map_artifacts.MapServerClient(maps.require_shared_map_server_config())
        actor = maps.resolve_map_actor("user-1", STATE["identity"][1])
        # The same scene twice would be one layer.
        other = catalog_layer("Top")
        other["source"] = {**other["source"], "item": "ANOTHER_SCENE"}
        bottom, hidden, top = (
            server.add_layer(actor, here.map_id, made)["layer"]["id"]
            for made in (catalog_layer("Bottom"), secret_layer(), other)
        )
        here.answer("Swap them", {"operations": [{"type": "reorder_layers", "order": [top, bottom]}], "reply": "Done."})
        layers = sorted(server.list_layers(actor, here.map_id)["items"], key=lambda layer: layer["order"])
        assert [layer["id"] for layer in layers] == [top, hidden, bottom]
        assert_unnamed(here.assistant.asked)


def test_the_search_text_names_only_layers_everyone_may_see(shared):
    details = {"title": "Harbour", "phases": [], "layers": [catalog_layer(), secret_layer()]}
    text = shared.modules.functions_map_artifact_jobs.build_map_summary(details, [], 0)
    assert "- Open imagery" in text
    assert_unnamed(text)


# --- A map in an answer ---------------------------------------------------------------------------


def drawn(*layers, **extra):
    return {"render_type": "azure_maps_openlayers", "success": True, "map_payload": {
        "title": "Harbour", "markers": [], "paths": [], "areas": [], "view": {"center": [WEST, NORTH], "zoom": 9},
        "layers": [{"id": f"L-000{number}", **layer} for number, layer in enumerate(layers, start=1)], **extra,
    }}


def test_a_map_in_an_answer_gives_only_the_number(shared):
    access = shared.modules.functions_map_layer_access
    result = drawn(catalog_layer(), secret_layer(), compare={"left": "L-0001", "right": "L-0002"}, hidden_layer_count=7)
    given = json.dumps(result)
    shown = access.hide_layers_in_result(result, "user-2")
    assert shown["map_payload"]["hidden_layer_count"] == 1 and not {"view", "compare"} & set(shown["map_payload"])
    assert_unnamed(shown)
    assert json.dumps(result) == given, "the stored map is not changed"
    assert_unnamed(access.hide_layers_in_result(given, "user-2"))
    kept = access.hide_layers_in_result(result, "user-1")["map_payload"]
    assert len(kept["layers"]) == 2 and "compare" in kept and "hidden_layer_count" not in kept
    placed = access.without_hidden_layers({**result["map_payload"], "markers": [{"longitude": 1, "latitude": 2}]}, "user-2")
    assert placed["view"], "with places of its own the map opens on them"


def test_a_conversation_without_uploaded_layers_loads_no_document_modules():
    """Every reader of a conversation uses the rule, so it brings the file check only when a layer needs it."""
    code = (
        "import sys, types; sys.path.insert(0, sys.argv[1]);"
        "sys.modules['functions_appinsights'] = types.SimpleNamespace(log_event=lambda *a, **k: None);"
        "import functions_map_layer_access as access;"
        "drawn = {'layers': [{'id': 'L-1', 'source': {'type': 'planetary_computer'}}]};"
        "assert access.without_hidden_layers(drawn, 'user-1') == drawn;"
        "loaded = {'functions_raster_layers', 'functions_documents', 'config'} & set(sys.modules);"
        "assert not loaded, loaded"
    )
    ran = subprocess.run([sys.executable, "-c", code, str(ROOT / "application/single_app")], capture_output=True, text=True, timeout=120)
    assert ran.returncode == 0, ran.stderr


def test_messages_for_a_model_or_an_export_hide_what_the_reader_may_not_see(shared):
    access = shared.modules.functions_map_layer_access
    messages = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "agent_citations": [{"function_result": json.dumps(drawn(secret_layer()))}, {"function_result": "7"}, "x"]},
    ]
    assert_unnamed(access.hide_layers_in_messages(messages, "user-2"))
    assert_unnamed(access.hide_layers_in_messages(messages, ""))
    assert SECRET in json.dumps(access.hide_layers_in_messages(messages, "user-1"))
    assert access.hide_layers_in_messages(messages, "user-2")[1]["agent_citations"][1:] == [{"function_result": "7"}, "x"]


def test_a_live_group_message_is_checked_for_each_person_who_gets_it(shared):
    """Runs the stream's own per-person step, with the action cards failing as they do when mail can't be reached."""
    source = (ROOT / "application/single_app/route_backend_collaboration.py").read_text(encoding="utf-8")
    step = next(
        node for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef) and node.name == "_collaboration_events_for_viewer"
    )

    def fails(*_args, **_options):
        raise RuntimeError("no mail")

    names = {
        "json": json, "logging": logging, "log_event": lambda *_args, **_options: None, "strip_private_chat_checks": lambda message: message,
        "refresh_checked_message": lambda message, source: message, "make_json_serializable": lambda value: value,
        "hide_layers_in_messages": shared.modules.functions_map_layer_access.hide_layers_in_messages,
    }
    event = {"event_type": "collaboration.message.created", "payload": {"message": {
        "role": "assistant", "agent_citations": [{"function_result": drawn(catalog_layer(), secret_layer())}],
    }}}
    sent = f"data: {json.dumps(event)}\n\n"
    for cards in (lambda messages, *_args: messages, fails):
        scope = {**names, "hydrate_m365_pending_action_cards": cards}
        exec(compile(ast.Module([step], []), "route_backend_collaboration.py", "exec"), scope)
        mine, theirs = (list(scope[step.name]([sent], person, "c"))[0] for person in ("user-1", "user-2"))
        assert SECRET in mine
        assert_unnamed(theirs)
        assert '"hidden_layer_count": 1' in theirs


def test_a_check_that_fails_hides_the_layer(shared, monkeypatch):
    access = shared.modules.functions_map_layer_access

    def broken(_source, _user_id):
        raise RuntimeError("the store is down")

    monkeypatch.setattr(sys.modules["functions_raster_layers"], "may_read_layer_file", broken)
    assert access.split_layers([catalog_layer(), secret_layer()], "user-1") == ([catalog_layer()], 1)


def test_every_reader_of_stored_maps_goes_through_the_check():
    app = ROOT / "application" / "single_app"
    maps = (app / "functions_azure_maps.py").read_text(encoding="utf-8")
    assert "without_hidden_layers(refreshed_payload, user_id)" in maps
    for name, times in (("route_backend_chats.py", 1), ("route_backend_conversation_export.py", 2)):
        source = (app / name).read_text(encoding="utf-8")
        assert source.count("hide_layers_in_messages(") == times, name


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
