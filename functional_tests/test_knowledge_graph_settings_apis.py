#!/usr/bin/env python3
# test_knowledge_graph_settings_apis.py
"""
Functional test for the knowledge graph section of the group and public settings APIs, and
the personal opt-in.
Version: 1.0.362
Implemented in: 1.0.353

This test ensures that the section is offered only when administrators allow the workspace,
that only its owner can change it, that a stale revision is refused, that a write keeps every
other stored field, and that a real change, and only a real change, records
``knowledge_graph_settings_change``. The group and public routes run for real in their shared
harnesses. The personal setting runs the real ``/api/user/settings`` route body.
"""

import ast
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask, jsonify, request

sys.path.append(str(Path(__file__).resolve().parent))

from test_support.agent_delegation import APP_ROOT, module_stub  # noqa: E402
from test_support.group_settings_harness import group_settings_environment  # noqa: E402
from test_support.module_imports import load_module_imports  # noqa: E402
from test_support.public_settings_harness import public_settings_environment  # noqa: E402


ON = {"enable_knowledge_graph": True, "knowledge_graph_require_workspace_assignment": False}
GROUP_ID = "5b6d0c5e-4f3a-4b8e-9d2c-1a7e3f9b2c41"
SCOPES = {
    "group": SimpleNamespace(
        environment=group_settings_environment, id=GROUP_ID, path=f"/api/groups/{GROUP_ID}/settings",
        allowlist="knowledge_graph_allowed_group_ids", type_switch="enable_knowledge_graph_group",
        owner_required="group_owner_required", not_enabled="group_knowledge_graph_not_enabled",
        changed="group_settings_changed", context_key="group_id",
        not_enabled_text="An administrator hasn't turned on the knowledge graph for this group.",
        seed=lambda env, **fields: env.seed_group(GROUP_ID, status="active", **fields),
        stored=lambda env: env.stored_group(GROUP_ID),
    ),
    "public": SimpleNamespace(
        environment=public_settings_environment, id="public-1", path="/api/public-workspaces/public-1/settings",
        allowlist="knowledge_graph_allowed_public_workspace_ids", type_switch="enable_knowledge_graph_public",
        owner_required="public_workspace_owner_required", not_enabled="public_workspace_knowledge_graph_not_enabled",
        changed="public_workspace_settings_changed", context_key="public_workspace_id",
        not_enabled_text="An administrator hasn't turned on the knowledge graph for this workspace.",
        seed=lambda env, **fields: env.seed_workspace("public-1", status="active", **fields),
        stored=lambda env: env.stored_workspace("public-1"),
    ),
}


@pytest.fixture(scope="module", params=list(SCOPES))
def loaded(request):
    with SCOPES[request.param].environment() as env:
        yield env, SCOPES[request.param], request.param


@pytest.fixture
def workspace(loaded):
    env, scope, name = loaded
    env.reset()
    env.settings.update(ON)
    scope.seed(env)
    env.as_user("owner-1")
    yield SimpleNamespace(env=env, scope=scope, name=name)
    env.reset()


def patch(workspace, body, revision=None):
    env, scope = workspace.env, workspace.scope
    revision = env.revision("knowledge_graph", scope.id) if revision is None else revision
    return env.call("PATCH", f"{scope.path}/knowledge-graph", {"revision": revision, **body})


def read(workspace):
    response = workspace.env.settings_read(workspace.scope.id)
    assert response.status_code == 200, response.get_json()
    return response.get_json()["settings"]


def toggles(workspace, enabled=False, **changes):
    """Every toggle the owner has: the graph is off and each source on until they say otherwise."""
    names = ("include_prompts",) if workspace.name == "public" else (
        "include_conversations", "include_generated_files", "include_prompts", "include_agents",
    )
    return {"enabled": enabled, **dict.fromkeys(names, True), **changes}


def changes_logged(workspace):
    return [call for call in workspace.env.activity.calls if call[0] == "log_knowledge_graph_settings_change"]


def backfills_queued(workspace):
    return [args for name, args, _ in workspace.env.graph_queue.calls if name == "notify_scope_enabled"]


def assert_refused(response, status, code, text=None):
    assert response.status_code == status, response.get_json()
    assert response.get_json()["error_code"] == code
    if text is not None:
        assert response.get_json()["error"] == text


def scans_queued(workspace):
    return [args for name, args, _ in workspace.env.graph_queue.calls if name == "notify_sources_changed"]


def test_the_graph_starts_off_with_every_source_on(workspace):
    settings = read(workspace)
    assert settings["knowledge_graph"] == {
        **toggles(workspace),
        "allowed_sources": ["prompt"] if workspace.name == "public" else [
            "conversation", "generated_file", "prompt", "agent",
        ],
        "revision": workspace.env.revision("knowledge_graph", workspace.scope.id),
    }
    assert "edit_knowledge_graph" in settings["settings_management"]["operations"]


def test_the_section_is_absent_unless_administrators_allow_the_workspace(workspace):
    env, scope = workspace.env, workspace.scope
    for denied in (
        {"enable_knowledge_graph": False},
        {scope.type_switch: False},
        {"knowledge_graph_require_workspace_assignment": True},
        {"knowledge_graph_require_workspace_assignment": True, scope.allowlist: ["another-workspace"]},
    ):
        env.settings.update(ON)
        env.settings.update({scope.type_switch: True, scope.allowlist: []})
        env.settings.update(denied)
        settings = read(workspace)
        assert "knowledge_graph" not in settings, denied
        assert settings["settings_management"]["reasons"]["edit_knowledge_graph"] == scope.not_enabled
        assert_refused(patch(workspace, {"enabled": True}), 403, scope.not_enabled, scope.not_enabled_text)
    env.settings.update({scope.type_switch: True, "knowledge_graph_require_workspace_assignment": True,
                         scope.allowlist: [scope.id]})
    assert "knowledge_graph" in read(workspace)
    assert "knowledge_graph" not in scope.stored(env)


def test_the_owner_turns_it_on_and_off(workspace):
    env, scope = workspace.env, workspace.scope
    before = scope.stored(env)
    response = patch(workspace, {"enabled": True})
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["settings"]["knowledge_graph"]["enabled"] is True
    stored = scope.stored(env)
    assert stored["knowledge_graph"] == toggles(workspace, enabled=True)
    ignored = {"knowledge_graph", "modifiedDate", "_etag", "_ts"}
    assert {k: v for k, v in stored.items() if k not in ignored} == {k: v for k, v in before.items() if k not in ignored}
    assert env.bumps == []

    name, args, kwargs = changes_logged(workspace)[0]
    assert args == ("owner-1", workspace.name, scope.id,
                    toggles(workspace), toggles(workspace, enabled=True))
    assert kwargs == {"workspace_name": stored["name"]}

    assert patch(workspace, {"enabled": False}).status_code == 200
    assert scope.stored(env)["knowledge_graph"]["enabled"] is False
    assert len(changes_logged(workspace)) == 2
    assert backfills_queued(workspace) == [(workspace.name, scope.id, "owner-1")], "Only turning it on reads documents."


def test_each_toggle_is_kept_when_the_other_changes(workspace):
    patch(workspace, {"include_prompts": False})
    patch(workspace, {"enabled": True})
    assert workspace.scope.stored(workspace.env)["knowledge_graph"] == toggles(
        workspace, enabled=True, include_prompts=False,
    )


def test_switching_a_source_off_is_logged_and_looked_at_without_reading_everything_again(workspace):
    patch(workspace, {"enabled": True})
    assert patch(workspace, {"include_prompts": False}).status_code == 200
    assert len(backfills_queued(workspace)) == 1
    assert scans_queued(workspace) == [(workspace.name, workspace.scope.id, "owner-1")]
    _name, args, _ = changes_logged(workspace)[-1]
    assert args[3:] == (toggles(workspace, enabled=True), toggles(workspace, enabled=True, include_prompts=False))


def test_a_source_administrators_do_not_allow_is_not_offered(workspace):
    workspace.env.settings[f"knowledge_graph_{workspace.name}_include_prompts"] = False
    assert "prompt" not in read(workspace)["knowledge_graph"]["allowed_sources"]


def test_saving_the_stored_value_again_logs_nothing(workspace):
    assert patch(workspace, {"enabled": False}).status_code == 200
    assert changes_logged(workspace) == []


def test_only_the_owner_may_change_it(workspace):
    env, scope = workspace.env, workspace.scope
    for caller in ("admin-1", "manager-1"):
        env.as_user(caller)
        assert_refused(patch(workspace, {"enabled": True}), 403, scope.owner_required)
    env.as_user("admin-1")
    settings = read(workspace)
    # An admin sees the section and why it is locked.
    assert settings["knowledge_graph"]["enabled"] is False
    assert settings["settings_management"]["reasons"]["edit_knowledge_graph"] == scope.owner_required
    assert "knowledge_graph" not in scope.stored(env)
    assert changes_logged(workspace) == []


def test_a_stale_revision_is_refused(workspace):
    stale = workspace.env.revision("knowledge_graph", workspace.scope.id)
    assert patch(workspace, {"enabled": True}).status_code == 200
    assert_refused(patch(workspace, {"enabled": False}, revision=stale), 409, workspace.scope.changed)
    assert workspace.scope.stored(workspace.env)["knowledge_graph"]["enabled"] is True


@pytest.mark.parametrize("body,text", [
    ({}, "Include enabled or an include setting to change."),
    ({"enabled": "true"}, "Set enabled to true or false."),
    ({"enabled": 1}, "Set enabled to true or false."),
    ({"include_prompts": None}, "Set include_prompts to true or false."),
    ({"enabled": True, "name": "x"}, "Only enabled and the include settings can be changed here."),
])
def test_the_body_is_strict(workspace, body, text):
    assert_refused(patch(workspace, body), 400, "invalid_request", text)
    assert "knowledge_graph" not in workspace.scope.stored(workspace.env)


def test_an_owner_choice_survives_administrators_turning_the_feature_off(workspace):
    patch(workspace, {"enabled": True})
    workspace.env.settings["enable_knowledge_graph"] = False
    assert "knowledge_graph" not in read(workspace)
    assert workspace.scope.stored(workspace.env)["knowledge_graph"]["enabled"] is True


def test_turning_the_graph_off_asks_for_its_files_to_be_cleared(workspace):
    patch(workspace, {"enabled": True})
    workspace.env.graph_queue.calls.clear()
    patch(workspace, {"enabled": False})
    assert [name for name, *_ in workspace.env.graph_queue.calls] == ["notify_scope_disabled"]


# ---------------------------------------------------------------------------
# The personal opt-in
# ---------------------------------------------------------------------------

def personal_route(monkeypatch, *, allowed, stored):
    """The real ``/api/user/settings`` body, with its storage and the resolver's answer supplied."""
    saved, logged, queued = [], [], []
    from functions_knowledge_graph_settings import get_personal_knowledge_graph_settings
    monkeypatch.setitem(sys.modules, "functions_knowledge_graph_settings", module_stub(
        "functions_knowledge_graph_settings", is_knowledge_graph_allowed_for_scope=lambda kind, user_id: allowed,
        get_personal_knowledge_graph_settings=get_personal_knowledge_graph_settings,
    ))
    monkeypatch.setitem(sys.modules, "functions_activity_logging", module_stub(
        "functions_activity_logging", log_knowledge_graph_settings_change=lambda *args: logged.append(args),
    ))
    monkeypatch.setitem(sys.modules, "functions_knowledge_graph_queue", module_stub(
        "functions_knowledge_graph_queue", notify_scope_enabled=lambda *args: queued.append(args),
        notify_scope_disabled=lambda *args: queued.append(("off", *args)),
        notify_sources_changed=lambda *args: queued.append(("sources", *args)),
    ))
    tree = ast.parse((APP_ROOT / "route_backend_users.py").read_text(encoding="utf-8"))
    route = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "user_settings")
    route.decorator_list = []
    namespace = {
        "LATEST_FEATURES_HIDDEN_VERSION_SETTING": "latestFeaturesHiddenVersion", "VERSION": "1.0.353",
        "get_current_user_id": lambda: "user-1",
        "get_user_settings": lambda user_id: {"id": user_id, "settings": dict(stored)},
        "jsonify": jsonify, "request": request,
        "normalize_latest_features_hidden_version": lambda value: value,
        "update_user_settings": lambda user_id, settings: saved.append((user_id, settings)) or True,
    }
    load_module_imports("route_backend_users.py", [route], namespace)
    exec(compile(ast.fix_missing_locations(ast.Module(body=[route], type_ignores=[])), "route", "exec"), namespace)

    def save(value, name="knowledge_graph_enabled"):
        with Flask(__name__).test_request_context(
            "/api/user/settings", method="POST", json={"settings": {name: value}},
        ):
            response, status = namespace["user_settings"]()
            return status, response.get_json()
    return save, saved, logged, queued


def test_a_user_opts_in_when_administrators_allow_it(monkeypatch):
    save, saved, logged, queued = personal_route(monkeypatch, allowed=True, stored={})
    assert save(True)[0] == 200
    assert saved == [("user-1", {"knowledge_graph_enabled": True})]
    [(*who, before, after)] = logged
    assert who == ["user-1", "personal", "user-1"] and before == {**after, "enabled": False}
    assert after["enabled"] and all(after.values()), "Every source is on until the user says otherwise."
    assert queued == [("personal", "user-1", "user-1")]


def test_a_user_turns_the_graph_off(monkeypatch):
    save, _saved, _logged, queued = personal_route(monkeypatch, allowed=False, stored={"knowledge_graph_enabled": True})
    assert save(False)[0] == 200
    assert queued == [("off", "personal", "user-1", "user-1")]


def test_a_user_switches_a_source_off(monkeypatch):
    save, saved, logged, queued = personal_route(monkeypatch, allowed=True, stored={"knowledge_graph_enabled": True})
    assert save(False, "knowledge_graph_include_memories")[0] == 200
    assert saved == [("user-1", {"knowledge_graph_include_memories": False})]
    assert logged[0][-1] == {**logged[0][-2], "include_memories": False}
    assert queued == [("sources", "personal", "user-1", "user-1")]
    assert save("no", "knowledge_graph_include_memories")[0] == 400


def test_a_user_cannot_opt_in_when_administrators_do_not_allow_it(monkeypatch):
    save, saved, logged, queued = personal_route(monkeypatch, allowed=False, stored={})
    status, body = save(True)
    assert status == 403
    assert body["error"] == "An administrator hasn't turned on the knowledge graph for your personal workspace."
    assert saved == [] and logged == []
    assert queued == []


def test_a_user_can_always_opt_out(monkeypatch):
    save, saved, logged, queued = personal_route(monkeypatch, allowed=False, stored={"knowledge_graph_enabled": True})
    assert save(False)[0] == 200
    assert saved == [("user-1", {"knowledge_graph_enabled": False})]
    assert logged[0][-1] == {**logged[0][-2], "enabled": False}
    assert ("personal", "user-1", "user-1") not in queued


def test_saving_the_same_choice_logs_nothing(monkeypatch):
    save, saved, logged, queued = personal_route(monkeypatch, allowed=True, stored={"knowledge_graph_enabled": True})
    assert save(True)[0] == 200
    assert len(saved) == 1 and logged == []
    assert queued == []


@pytest.mark.parametrize("value", ["true", 1, None, {}])
def test_the_personal_choice_is_a_boolean_only(monkeypatch, value):
    save, saved, _logged, _queued = personal_route(monkeypatch, allowed=True, stored={})
    assert save(value) == (400, {"error": "Invalid knowledge graph preference"})
    assert saved == []


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
