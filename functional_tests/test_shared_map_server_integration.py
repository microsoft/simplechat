#!/usr/bin/env python3
# test_shared_map_server_integration.py
"""
Functional test for SimpleChat's shared map source on the Azure Maps action.
Version: 1.0.368
Implemented in: 1.0.75

This test ensures that the Azure Maps action's shared map source works end to end against the real
map server engine (in memory): an agent opens a map, adds features in parts of 40, starts a phase,
skips features already on the map and reads the map back, each call leaving a change card result.
It also checks the admin settings validation, that the scope of a map follows the conversation (a
person's own conversations, or a group's where only Owners, Admins and Document Managers write), the
browser-facing routes' security decorators, and that the V2 change cards and live panel only ever
write action output as text, with their reading logic run in Node.
"""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "application" / "single_app"
CHAT_DIR = ROOT / "application" / "v2_ui" / "src" / "components" / "chat"
sys.path.insert(0, str(ROOT / "functional_tests"))

from test_support.versioning import assert_app_version_at_least  # noqa: E402
from test_support import map_server_harness as harness  # noqa: E402
from test_support.shared_map_harness import (  # noqa: E402
    GROUP_CONVERSATION, MAP_SERVER_URL, PERSONAL_CONVERSATION, STATE, ClientSession, map_action, points, reset_state,
    shared_map_modules,
)

IMPLEMENTED_IN = "1.0.75"

def test_admin_settings_accept_only_safe_map_server_addresses():
    print("Testing shared map server settings validation...")
    with shared_map_modules() as modules:
        settings = modules.shared_map_settings
        assert settings.normalize_map_server_url("https://maps.example.com/") == "https://maps.example.com"
        assert settings.normalize_map_server_url("http://localhost:8080") == "http://localhost:8080"
        for bad in ("http://maps.example.com", "https://user:pass@maps.example.com", "https://maps.example.com/?x=1", "ftp://x"):
            with pytest.raises(ValueError):
                settings.normalize_map_server_url(bad)
        assert settings.normalize_map_server_audience("api://map-server/.default") == "api://map-server"
        with pytest.raises(ValueError):
            settings.normalize_map_server_audience("api://map server")

        reset_state()
        shared = modules.functions_shared_maps
        assert shared.get_shared_map_server_config() == {"url": MAP_SERVER_URL, "audience": harness.AUDIENCE}
        assert shared.get_shared_map_server_config({**STATE["settings"], "enable_shared_map_server": False}) is None
        assert shared.get_shared_map_server_config({**STATE["settings"], "shared_map_server_url": "http://evil.example"}) is None
        with pytest.raises(shared.SharedMapError) as raised:
            shared.require_shared_map_server_config({"enable_shared_map_server": False})
        assert raised.value.status == 503
    print("Settings validation passed!")


def test_map_scope_follows_the_conversation():
    print("Testing who a map call acts for...")
    reset_state()
    with shared_map_modules() as modules:
        resolve = modules.functions_shared_maps.resolve_map_actor
        SharedMapError = modules.functions_shared_maps.SharedMapError

        personal = resolve("user-1", PERSONAL_CONVERSATION)
        assert (personal.scope, personal.can_write) == ("user:user-1", True)

        manager = resolve("user-1", GROUP_CONVERSATION)
        assert (manager.scope, manager.can_write) == ("group:team-1", True)
        member = resolve("user-2", GROUP_CONVERSATION)
        assert (member.scope, member.can_write) == ("group:team-1", False)
        assert member.header_payload(write=True)["access"] == "read"

        # Someone outside the conversation, a missing conversation and a member without a group role
        # all get the same answer, so the response doesn't confirm the conversation exists.
        for user_id, conversation_id in (("user-9", PERSONAL_CONVERSATION), ("user-1", "conv-missing"), ("user-3", GROUP_CONVERSATION)):
            with pytest.raises(SharedMapError) as raised:
                resolve(user_id, conversation_id)
            assert raised.value.status == 404, (user_id, conversation_id)
    print("Map scope passed!")


def test_action_builds_a_shared_map_against_the_map_server():
    print("Testing the shared map functions against the map server...")
    reset_state()
    # The app sets up its token validator and store on startup, which TestClient runs as a context manager.
    with harness.make_client() as test_client, shared_map_modules() as modules:
        session = ClientSession(test_client)
        action = map_action(modules, session)
        render_type = modules.functions_shared_maps.SHARED_MAP_CHANGE_RENDER_TYPE

        opened = action.open_map(title="Case 42", first_phase_name="Initial")
        assert opened["success"] is True, opened
        assert opened["render_type"] == render_type
        change = opened["shared_map"]
        map_id = change["map_id"]
        assert re.fullmatch(r"map-[0-9a-f]{20}", map_id)
        assert (change["action"], change["phase"]["id"], change["conversation_id"]) == ("create_map", "P1", PERSONAL_CONVERSATION)
        assert change["source_action_name"] == "case_map"

        # Opening again finds the same map instead of drawing a new one, and leaves no change card.
        reopened = action.open_map(title="Another")
        assert (reopened["map_id"], reopened["created"], "render_type" in reopened) == (map_id, False, False), reopened

        added = action.add_to_map(features_json=json.dumps(points(90)))
        assert added["success"] is True, added
        assert session.batches == 3, "90 features go in parts of 40"
        assert (added["shared_map"]["added"], len(added["shared_map"]["labels"])) == (90, 5)
        assert added["shared_map"]["phase"]["id"] == "P1"
        version_after_add = added["shared_map"]["version"]

        repeated = action.add_to_map(features_json=json.dumps(points(3)))
        assert (repeated["shared_map"]["added"], repeated["shared_map"]["skipped"]) == (0, 3), repeated

        phase = action.start_phase(name="Follow-up", description="What the second pass found")
        assert phase["shared_map"]["phase"]["id"] == "P2", phase
        follow_up = action.add_to_map(locations_json=json.dumps(points(2, prefix="Hotel")[:1]))
        assert follow_up["shared_map"]["phase"]["id"] == "P2"

        summary = action.get_map_summary()
        assert summary["success"] is True, summary

        shown = action.show_map(as_of_version=version_after_add)
        assert (shown["shared_map"]["action"], shown["shared_map"]["version"]) == ("show", version_after_add)

        client = action._shared_map_client()
        actor = action._shared_map_actor()
        snapshot = client.snapshot(actor, map_id)
        assert len(snapshot["markers"]) == 91
        assert {phase["id"]: phase["feature_count"] for phase in snapshot["phases"]} == {"P1": 90, "P2": 1}
        assert client.snapshot(actor, map_id, as_of_version=version_after_add)["phases"][0]["feature_count"] == 90

        # Only IDs in the map server's own forms go into a map server URL; anything else is refused before a request.
        errors = modules.functions_shared_maps.SharedMapError
        requests_before = session.requests
        for bad_map in ("../../v1/tiles", "map-1", "map-0123456789abcdef0123/../x", "https://elsewhere.example"):
            with pytest.raises(errors) as refused:
                client.snapshot(actor, bad_map)
            assert refused.value.code == "invalid_map_id", bad_map
        for bad_feature in ("../changes", "F-1", "F-0001?x=1"):
            with pytest.raises(errors) as refused:
                client.update_feature(actor, map_id, bad_feature, {"changes": {}})
            assert refused.value.code == "invalid_feature_id", bad_feature
        with pytest.raises(errors):
            client.tile("../../v1/maps", 0, 0, 0)
        assert session.requests == requests_before
        for call in (
            lambda: client.update_layer(actor, map_id, "../changes", {"opacity": 0.5}),
            lambda: client.remove_layer(actor, map_id, "F-0001", "x"),
            lambda: client.add_layer(actor, map_id, {"title": "x", "url": "https://evil.example/{z}/{x}/{y}"}),
            lambda: client.update_layer(actor, map_id, "L-0001", {"source": {}}),
        ):
            with pytest.raises(errors) as refused:
                call()
            assert refused.value.code in ("invalid_layer_id", "invalid_layer")
        assert session.requests == requests_before

        # A layer goes to the map server and comes back in the snapshot in the contract's form.
        cases = json.loads((ROOT / "functional_tests" / "test_support" / "map_layer_contract_cases.json").read_text(encoding="utf-8"))
        layer = cases["accepted"][0]["layer"]
        layer_id = client.add_layer(actor, map_id, layer)["layer"]["id"]
        client.update_layer(actor, map_id, layer_id, {"opacity": 0.5})
        assert [(item["id"], item["opacity"]) for item in client.list_layers(actor, map_id)["items"]] == [(layer_id, 0.5)]
        shown_layer = client.snapshot(actor, map_id)["layers"][0]
        assert {name: shown_layer[name] for name in layer} == {**layer, "opacity": 0.5}
        client.remove_layer(actor, map_id, layer_id, "Cloudy")
        assert client.snapshot(actor, map_id)["layers"] == []

        retracted = action.retract_map_feature(feature_id="../../admin", reason="x")
        assert (retracted["success"], retracted["error_type"]) == (False, "invalid_feature_id"), retracted
    print("Shared map functions passed!")


def test_group_members_without_a_writing_role_only_read():
    print("Testing read-only group members...")
    reset_state()
    with harness.make_client() as test_client, shared_map_modules() as modules:
        session = ClientSession(test_client)
        STATE["identity"] = ("user-1", GROUP_CONVERSATION)
        manager = map_action(modules, session)
        created = manager.open_map(title="Team map")
        assert created["success"] is True, created

        STATE["identity"] = ("user-2", GROUP_CONVERSATION)
        member = map_action(modules, session)
        refused = member.add_to_map(features_json=json.dumps(points(1)))
        assert (refused["success"], refused["error_type"]) == (False, "read_only"), refused
        assert member.get_map_summary()["success"] is True
    print("Read-only group members passed!")


def test_routes_are_secured_and_registered():
    print("Testing the shared map routes...")
    source = (APP_DIR / "route_backend_shared_maps.py").read_text(encoding="utf-8")
    routes = re.findall(r"@bp\.route\(([^)]*)\)\n(\s*@[^\n]+\n){3}", source)
    assert len(routes) == 8, routes
    for block in re.finditer(r"@bp\.route\([^)]*\)\n((?:\s*@[^\n]+\n){3})", source):
        decorators = [line.strip() for line in block.group(1).strip().splitlines()]
        assert decorators == ["@swagger_route(security=get_auth_security())", "@login_required", "@user_required"], decorators
    # A browser changes a map by going back to an earlier version or by describing the change, and no other way.
    writes = re.findall(r'@bp\.route\("([^"]+)", methods=\["(?!GET)[A-Z]+"\]\)', source)
    assert writes == ["/api/shared-maps/<map_id>/restore", "/api/shared-maps/<map_id>/changes/<change_id>/undo", "/api/shared-maps/<map_id>/assist"], writes
    # The routes check IDs with the same patterns the map server client enforces on every URL it builds.
    for pattern in ("MAP_ID_PATTERN.fullmatch", "TILESET_PATTERN.fullmatch", "PHASES_PATTERN"):
        assert pattern in source, pattern
    client_source = (APP_DIR / "functions_shared_maps.py").read_text(encoding="utf-8")
    assert 'MAP_ID_PATTERN = re.compile(r"^map-[0-9a-f]{20}$")' in client_source

    app_source = (APP_DIR / "app.py").read_text(encoding="utf-8")
    assert "register_route_backend_shared_maps" in app_source
    print("Routes passed!")


def test_action_settings_hide_the_key_for_the_shared_source():
    print("Testing the action editors' map source...")
    stepper = (APP_DIR / "static" / "js" / "plugin_modal_stepper.js").read_text(encoding="utf-8")
    assert "map_source: mapSource,\n        lookup_groups: this.getAzureMapsLookupGroups()," in stepper
    assert "key: shared ? '' :" in stepper
    template = (APP_DIR / "templates" / "_plugin_modal.html").read_text(encoding="utf-8")
    assert 'id="azure-maps-source"' in template and 'value="shared_map_server"' in template
    registry = (ROOT / "application" / "v2_ui" / "src" / "lib" / "workspaceActionRegistry.ts").read_text(encoding="utf-8")
    assert "choice('map_source', 'Map source'" in registry
    tester = (APP_DIR / "functions_action_connection_tests.py").read_text(encoding="utf-8")
    assert "if get_azure_maps_source(manifest) == AZURE_MAPS_SOURCE_SHARED_SERVER:" in tester
    print("Action editors passed!")


def test_v2_shared_map_ui_writes_output_only_as_text():
    print("Testing the V2 change cards and live map panel...")
    panel = (CHAT_DIR / "SharedMapPanel.tsx").read_text(encoding="utf-8")
    card = (CHAT_DIR / "SharedMapChangeCard.tsx").read_text(encoding="utf-8")
    for name, source in (("SharedMapPanel.tsx", panel), ("SharedMapChangeCard.tsx", card)):
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "dangerouslySetInnerHTML", "document.write"):
            assert sink not in source, f"{name} must not use {sink}"
        assert "http://" not in source and "https://" not in source, f"{name} must not name an external URL"
    # The popup is the inline maps' text-only popup, OpenLayers' HTML attribution is off, and tiles and
    # events go through SimpleChat's own routes.
    assert "import { createPopup" in panel
    assert "ol.control.defaults.defaults({ attribution: false })" in panel
    assert "url: apiUrl(tileUrlTemplate)" in panel
    assert "new EventSource(apiUrl(sharedMapEventsPath(" in panel

    message_list = (CHAT_DIR / "MessageList.tsx").read_text(encoding="utf-8")
    assert "<SharedMapChangeCards citations={message.agent_citations} />" in message_list
    chat_page = (ROOT / "application" / "v2_ui" / "src" / "pages" / "ChatPage.tsx").read_text(encoding="utf-8")
    assert "<SharedMapPanel />" in chat_page and "<SharedMapHeaderButton />" in chat_page
    assert "enable_shared_map_server" in chat_page
    print("V2 shared map UI passed!")


def test_classic_change_card_and_viewer_write_output_only_as_text():
    print("Testing the classic change card and map viewer...")
    viewer = (APP_DIR / "static" / "js" / "shared-map-viewer.js").read_text(encoding="utf-8")
    inline_maps = (APP_DIR / "static" / "js" / "chat" / "chat-inline-maps.js").read_text(encoding="utf-8")
    card_start = inline_maps.index("function createSharedMapChangeCard(")
    card = inline_maps[card_start:inline_maps.index("export async function renderInlineAzureMaps(")]
    for name, source in (("shared-map-viewer.js", viewer), ("createSharedMapChangeCard", card)):
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "display:none", "display = 'none'", 'display = "none"'):
            assert sink not in source, f"{name} must not use {sink}"
    assert "attribution: false" in viewer
    assert "/api/shared-maps/tiles/${tileset}/{z}/{x}/{y}" in viewer and "TILESET_PATTERN.test(tileset)" in viewer
    assert "anchor.href = `/maps/${encodeURIComponent(change.map_id)}?${query.toString()}`;" in card
    assert "SHARED_MAP_FUNCTION_NAMES.has(String(citation?.function_name" in inline_maps

    route = (APP_DIR / "route_frontend_shared_maps.py").read_text(encoding="utf-8")
    assert (
        '@bp.route("/maps/<map_id>", methods=["GET"])\n'
        "    @swagger_route(security=get_auth_security())\n"
        "    @login_required\n"
        "    @user_required\n"
    ) in route
    assert "sanitize_settings_for_user(settings)" in route
    print("Classic change card and viewer passed!")


def test_v2_shared_map_logic_runs_in_node():
    if shutil.which("node") is None:
        pytest.skip("Node is not installed")
    subprocess.run(["node", str(ROOT / "functional_tests" / "test_v2_shared_map_logic.mjs")], cwd=ROOT, check=True)


def test_version_was_incremented():
    assert_app_version_at_least(IMPLEMENTED_IN)


if __name__ == "__main__":
    tests = [
        test_admin_settings_accept_only_safe_map_server_addresses,
        test_map_scope_follows_the_conversation,
        test_action_builds_a_shared_map_against_the_map_server,
        test_group_members_without_a_writing_role_only_read,
        test_routes_are_secured_and_registered,
        test_action_settings_hide_the_key_for_the_shared_source,
        test_v2_shared_map_ui_writes_output_only_as_text,
        test_classic_change_card_and_viewer_write_output_only_as_text,
        test_v2_shared_map_logic_runs_in_node,
        test_version_was_incremented,
    ]
    failures = 0
    for test in tests:
        try:
            test()
        except Exception as exc:  # noqa: BLE001 - report every failing check
            failures += 1
            print(f"FAILED {test.__name__}: {exc}")
    print(f"\n{len(tests) - failures}/{len(tests)} tests passed")
    sys.exit(1 if failures else 0)
