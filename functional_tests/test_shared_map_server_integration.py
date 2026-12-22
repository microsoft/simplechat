#!/usr/bin/env python3
# test_shared_map_server_integration.py
"""
Functional test for SimpleChat's shared map source on the Azure Maps action.
Version: 1.0.367
Implemented in: 1.0.75

This test ensures that the Azure Maps action's shared map source works end to end against the real
map server engine (in memory): an agent opens a map, adds features in parts of 40, starts a phase,
skips features already on the map and reads the map back, each call leaving a change card result.
It also checks the admin settings validation, that the scope of a map follows the conversation (a
person's own conversations, or a group's where only Owners, Admins and Document Managers write), the
browser-facing routes' security decorators, and that the V2 change cards and live panel only ever
write action output as text, with their reading logic run in Node.
"""

import contextlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / "application" / "single_app"
CHAT_DIR = ROOT / "application" / "v2_ui" / "src" / "components" / "chat"
sys.path.insert(0, str(ROOT / "functional_tests"))

from test_support.versioning import assert_app_version_at_least  # noqa: E402
from test_support import map_server_harness as harness  # noqa: E402

IMPLEMENTED_IN = "1.0.75"
MAP_SERVER_URL = "http://localhost"
PERSONAL_CONVERSATION = "conv-personal"
GROUP_CONVERSATION = "conv-group"

# What the stubbed SimpleChat modules answer. Each test sets what it needs.
STATE = {}


def _reset_state():
    STATE.clear()
    STATE.update(
        settings={
            "enable_shared_map_server": True,
            "shared_map_server_url": MAP_SERVER_URL,
            "shared_map_server_audience": harness.AUDIENCE,
        },
        conversations={
            PERSONAL_CONVERSATION: {"id": PERSONAL_CONVERSATION, "user_id": "user-1", "access": {}},
            GROUP_CONVERSATION: {
                "id": GROUP_CONVERSATION,
                "members": ["user-1", "user-2", "user-3"],
                "access": {"group_id": "team-1"},
            },
        },
        roles={("team-1", "user-1"): "DocumentManager", ("team-1", "user-2"): "User"},
        identity=("user-1", PERSONAL_CONVERSATION),
    )


class _Conversations:
    def read_item(self, item, partition_key):
        conversation = STATE["conversations"].get(item)
        if conversation is None:
            raise _cosmos_not_found()
        from azure.cosmos._cosmos_responses import CosmosDict

        # The installed SDK's own response type, as the real container returns it.
        return CosmosDict(dict(conversation), response_headers={})


def _cosmos_not_found():
    from azure.cosmos.exceptions import CosmosResourceNotFoundError

    return CosmosResourceNotFoundError(message="Not found")


def _participation(user_id, conversation):
    if conversation.get("user_id") == user_id or user_id in conversation.get("members", []):
        return dict(conversation.get("access") or {})
    raise PermissionError("not a participant")


def _passthrough_decorator(*args, **kwargs):
    def decorate(function):
        return function

    return decorate


def _stub(name, **attributes):
    module = types.ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    return module


@contextlib.contextmanager
def _shared_map_modules():
    """The real shared map modules, with SimpleChat's heavier dependencies stubbed, restored afterwards."""
    stubs = {
        "config": _stub("config", cosmos_conversations_container=_Conversations(), SECRET_KEY="functional-test-secret"),
        "functions_appinsights": _stub("functions_appinsights", log_event=lambda *args, **kwargs: None),
        "functions_collaboration": _stub(
            "functions_collaboration",
            build_conversation_participation_context=_participation,
            get_collaboration_conversation_for_source=lambda conversation: None,
            is_group_collaboration_conversation=lambda shared: False,
        ),
        "functions_group": _stub(
            "functions_group",
            find_group_by_id=lambda group_id: {"id": group_id},
            get_user_role_in_group=lambda group, user_id: STATE["roles"].get((group["id"], user_id)),
        ),
        "functions_settings": _stub("functions_settings", get_settings=lambda: STATE["settings"]),
        "functions_authentication": _stub(
            "functions_authentication", get_current_user_id=lambda: None, get_current_user_info=lambda: {},
        ),
        "agent_execution_context": _stub(
            "agent_execution_context",
            current_agent_execution=lambda: SimpleNamespace(
                identity=SimpleNamespace(user_id=STATE["identity"][0], conversation_id=STATE["identity"][1]),
            ),
        ),
        "semantic_kernel": _stub("semantic_kernel"),
        "semantic_kernel.functions": _stub("semantic_kernel.functions", kernel_function=_passthrough_decorator),
        "semantic_kernel_plugins": _stub("semantic_kernel_plugins", __path__=[]),
        "semantic_kernel_plugins.plugin_invocation_logger": _stub(
            "semantic_kernel_plugins.plugin_invocation_logger", plugin_function_logger=_passthrough_decorator,
        ),
    }
    loaded = ("map_layer_contract", "shared_map_settings", "functions_shared_maps", "functions_shared_map_action")
    saved = {name: sys.modules.get(name) for name in (*stubs, *loaded)}
    try:
        sys.modules.update(stubs)
        modules = {}
        for name in loaded:
            spec = importlib.util.spec_from_file_location(name, APP_DIR / f"{name}.py")
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
            modules[name] = module
        yield SimpleNamespace(**modules)
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


class _StaticTokens:
    def token(self, audience):
        return harness.make_token(audience=audience)


class _TestClientSession:
    """`requests`-style calls answered by the map server app in memory. Counts requests and feature batches."""

    def __init__(self, client):
        self._client = client
        self.batches = 0
        self.requests = 0

    def request(self, method, url, *, headers=None, json=None, params=None, timeout=None, allow_redirects=False, stream=False):
        self.requests += 1
        if url.endswith("/features:batch"):
            self.batches += 1
        return self._client.request(method, url, headers=headers, json=json, params=params)


def _action(modules, session):
    class Action(modules.functions_shared_map_action.SharedMapActionFunctions):
        manifest = {"name": "case_map", "display_name": "Case map"}

    Action._shared_map_client_factory = staticmethod(
        lambda config: modules.functions_shared_maps.MapServerClient(config, token_source=_StaticTokens(), session=session)
    )
    return Action()


def _points(count, *, prefix="Stop"):
    return [
        {
            "label": f"{prefix} {index}",
            "longitude": -84.4 + index * 0.001,
            "latitude": 33.7 + index * 0.001,
            "category": "Vehicle" if index % 2 else "Lodging",
            "source": {"system": "records", "record_id": f"{prefix.lower()}-{index}"},
        }
        for index in range(count)
    ]


def test_admin_settings_accept_only_safe_map_server_addresses():
    print("Testing shared map server settings validation...")
    with _shared_map_modules() as modules:
        settings = modules.shared_map_settings
        assert settings.normalize_map_server_url("https://maps.example.com/") == "https://maps.example.com"
        assert settings.normalize_map_server_url("http://localhost:8080") == "http://localhost:8080"
        for bad in ("http://maps.example.com", "https://user:pass@maps.example.com", "https://maps.example.com/?x=1", "ftp://x"):
            with pytest.raises(ValueError):
                settings.normalize_map_server_url(bad)
        assert settings.normalize_map_server_audience("api://map-server/.default") == "api://map-server"
        with pytest.raises(ValueError):
            settings.normalize_map_server_audience("api://map server")

        _reset_state()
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
    _reset_state()
    with _shared_map_modules() as modules:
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
    _reset_state()
    # The app sets up its token validator and store on startup, which TestClient runs as a context manager.
    with harness.make_client() as test_client, _shared_map_modules() as modules:
        session = _TestClientSession(test_client)
        action = _action(modules, session)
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

        added = action.add_to_map(features_json=json.dumps(_points(90)))
        assert added["success"] is True, added
        assert session.batches == 3, "90 features go in parts of 40"
        assert (added["shared_map"]["added"], len(added["shared_map"]["labels"])) == (90, 5)
        assert added["shared_map"]["phase"]["id"] == "P1"
        version_after_add = added["shared_map"]["version"]

        repeated = action.add_to_map(features_json=json.dumps(_points(3)))
        assert (repeated["shared_map"]["added"], repeated["shared_map"]["skipped"]) == (0, 3), repeated

        phase = action.start_phase(name="Follow-up", description="What the second pass found")
        assert phase["shared_map"]["phase"]["id"] == "P2", phase
        follow_up = action.add_to_map(locations_json=json.dumps(_points(2, prefix="Hotel")[:1]))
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
    _reset_state()
    with harness.make_client() as test_client, _shared_map_modules() as modules:
        session = _TestClientSession(test_client)
        STATE["identity"] = ("user-1", GROUP_CONVERSATION)
        manager = _action(modules, session)
        created = manager.open_map(title="Team map")
        assert created["success"] is True, created

        STATE["identity"] = ("user-2", GROUP_CONVERSATION)
        member = _action(modules, session)
        refused = member.add_to_map(features_json=json.dumps(_points(1)))
        assert (refused["success"], refused["error_type"]) == (False, "read_only"), refused
        assert member.get_map_summary()["success"] is True
    print("Read-only group members passed!")


def test_routes_are_secured_and_registered():
    print("Testing the shared map routes...")
    source = (APP_DIR / "route_backend_shared_maps.py").read_text(encoding="utf-8")
    routes = re.findall(r"@bp\.route\(([^)]*)\)\n(\s*@[^\n]+\n){3}", source)
    assert len(routes) == 5, routes
    for block in re.finditer(r"@bp\.route\([^)]*\)\n((?:\s*@[^\n]+\n){3})", source):
        decorators = [line.strip() for line in block.group(1).strip().splitlines()]
        assert decorators == ["@swagger_route(security=get_auth_security())", "@login_required", "@user_required"], decorators
    assert 'methods=["GET"]' in source and "POST" not in source, "the browser only reads shared maps"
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
