# test_public_directory_visibility_save.py
#!/usr/bin/env python3
"""
Functional test for the classic public directory visibility save fix.
Version: 1.0.182
Implemented in: 1.0.182

This test ensures that choosing which public workspaces chat uses in the classic
directory is saved even when an unrelated stored setting would fail validation,
that a bulk action saves once, that a failed save is shown to the user, and that
with nothing saved yet every workspace stays visible to chat instead of only the
one a chat handoff names.
"""

import ast
import copy
import json
import logging
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from flask import Flask, jsonify, request

sys.path.append(str(Path(__file__).resolve().parent))
from test_support.versioning import assert_app_version_at_least


REPO_ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = REPO_ROOT / "application" / "single_app"
DIRECTORY_SCRIPT = APP_ROOT / "static" / "js" / "public" / "public_directory.js"
PROBE = Path(__file__).resolve().parent / "test_support" / "public_directory_save_probe.js"
WORKSPACES = [{"id": "ws-a", "name": "A"}, {"id": "ws-b", "name": "B"}, {"id": "ws-c", "name": "C"}]
# A user who hid the Latest Features link on an earlier version keeps that value after
# an upgrade, and the settings route refuses it, with everything sent alongside it.
STALE_SETTINGS = {
    "latestFeaturesHiddenVersion": "0.260.002",
    "darkModeEnabled": True,
    "publicDirectorySettings": {"ws-a": True},
}


def run_directory(event, stored_settings, *, clicked=None, clicked_visible=False, post_statuses=None):
    """Run the real directory script for one click and return what it sent."""
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is not installed")
    scenario = {
        "event": event,
        "storedSettings": stored_settings,
        "workspaces": WORKSPACES,
        "clickedWorkspaceId": clicked,
        "clickedVisible": clicked_visible,
        "postStatuses": post_statuses or [],
    }
    with tempfile.TemporaryDirectory() as folder:
        scenario_path = Path(folder) / "scenario.json"
        scenario_path.write_text(json.dumps(scenario), encoding="utf-8")
        completed = subprocess.run(
            [node, str(PROBE), str(DIRECTORY_SCRIPT), str(scenario_path)],
            capture_output=True, text=True, timeout=60, check=False,
        )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def load_settings_route(stored_settings):
    """Load the real user settings route with an in-memory settings document."""
    source = APP_ROOT / "route_backend_users.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    registrar = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "register_route_backend_users"
    )
    route = next(
        node for node in registrar.body
        if isinstance(node, ast.FunctionDef) and node.name == "user_settings"
    )
    route.decorator_list = []
    document = {"id": "user-1", "settings": copy.deepcopy(stored_settings)}
    writes = []

    def update_settings(_user_id, partial):
        writes.append(copy.deepcopy(partial))
        document["settings"].update(copy.deepcopy(partial))
        return True

    namespace = {
        "APPROVAL_MODES": (),
        "AI_NOTICE_USER_SETTINGS_KEY": "aiNoticeDismissal",
        "ARTIFACT_SAVE_MODE_SETTING": "artifactSaveMode",
        "is_artifact_save_mode": lambda value: value in ("always", "ask", "never"),
        "LATEST_FEATURES_HIDDEN_VERSION_SETTING": "latestFeaturesHiddenVersion",
        "VERSION": "1.0.182",
        "normalize_latest_features_hidden_version": (
            lambda value: (str(value).strip() or None) if value is not None else None
        ),
        "get_current_user_id": lambda: "user-1",
        "get_user_settings": lambda _user_id: copy.deepcopy(document),
        "sanitize_settings_for_user": copy.deepcopy,
        "update_user_settings": update_settings,
        "jsonify": jsonify,
        "request": request,
        "logging": logging,
        "log_event": lambda *args, **kwargs: None,
    }
    module = ast.fix_missing_locations(ast.Module(body=[route], type_ignores=[]))
    exec(compile(module, str(source), "exec"), namespace)
    app = Flask(__name__)

    def post(body):
        with app.test_request_context("/api/user/settings", method="POST", json=body):
            response, status = namespace["user_settings"]()
            return status, response.get_json()

    return post, writes


def load_handoff_helper(workspaces, roles):
    """Load the chat page's public handoff helper with persistence doubles."""
    source = APP_ROOT / "route_frontend_chats.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    helper = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "_ensure_public_chat_workspace_visible"
    ]
    persisted = []
    namespace = {
        "find_public_workspace_by_id": workspaces.get,
        "get_user_role_in_public_workspace": lambda workspace, user_id: roles.get((workspace["id"], user_id)),
        "add_visible_public_workspace": lambda user_id, workspace_id: persisted.append((user_id, workspace_id)),
    }
    exec(compile(ast.Module(body=helper, type_ignores=[]), str(source), "exec"), namespace)
    return namespace["_ensure_public_chat_workspace_visible"], persisted


def load_add_visible(stored_settings):
    """Load add_visible_public_workspace with an in-memory settings document."""
    source = APP_ROOT / "functions_public_workspaces.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    function = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "add_visible_public_workspace"
    ]
    document = {"settings": copy.deepcopy(stored_settings)}
    writes = []
    fake_settings = type(sys)("functions_settings")
    fake_settings.get_user_settings = lambda _user_id: copy.deepcopy(document)
    fake_settings.update_user_settings = lambda _user_id, partial: writes.append(copy.deepcopy(partial))
    namespace = {}
    exec(compile(ast.Module(body=function, type_ignores=[]), str(source), "exec"), namespace)
    original = sys.modules.get("functions_settings")
    sys.modules["functions_settings"] = fake_settings

    def add(workspace_id):
        try:
            namespace["add_visible_public_workspace"]("user-1", workspace_id)
        finally:
            if original is None:
                sys.modules.pop("functions_settings", None)
            else:
                sys.modules["functions_settings"] = original
        return writes

    return add


HANDOFF = {"search_documents": "true", "doc_scope": "public", "workspace_id": "ws-member"}
MEMBER_WORKSPACES = {"ws-member": {"id": "ws-member"}}
MEMBER_ROLES = {("ws-member", "user-1"): "DocumentManager"}


def test_version():
    assert_app_version_at_least("1.0.182")


def test_settings_route_still_refuses_the_whole_update_with_a_stale_value():
    """The cause: posting every stored setting back carries a value the route refuses."""
    post, writes = load_settings_route(STALE_SETTINGS)
    everything = copy.deepcopy(STALE_SETTINGS)
    everything["publicDirectorySettings"].update({"ws-b": True, "ws-c": True})

    assert post({"settings": everything})[0] == 400
    assert writes == []
    status, _body = post({"settings": {"publicDirectorySettings": everything["publicDirectorySettings"]}})
    assert status == 200
    assert writes == [{"publicDirectorySettings": {"ws-a": True, "ws-b": True, "ws-c": True}}]


def test_all_visible_saves_once_with_only_the_directory_settings():
    result = run_directory("click:#allVisibleBtn", STALE_SETTINGS)

    assert len(result["posts"]) == 1
    assert set(result["posts"][0]["settings"]) == {"publicDirectorySettings"}
    assert result["posts"][0]["settings"]["publicDirectorySettings"] == {
        "ws-a": True, "ws-b": True, "ws-c": True,
    }
    assert result["toasts"] == []


def test_the_directory_save_is_accepted_by_the_real_route():
    """The body the directory sends now passes the route that refused it before."""
    result = run_directory("click:#allVisibleBtn", STALE_SETTINGS)
    post, writes = load_settings_route(STALE_SETTINGS)

    assert post(result["posts"][0])[0] == 200
    assert writes[0]["publicDirectorySettings"] == {"ws-a": True, "ws-b": True, "ws-c": True}


def test_a_failed_save_is_shown_to_the_user():
    result = run_directory("click:#allHiddenBtn", STALE_SETTINGS, post_statuses=[400])

    assert len(result["posts"]) == 1
    assert len(result["toasts"]) == 1
    assert result["toasts"][0]["variant"] == "danger"
    assert "not saved" in result["toasts"][0]["message"]


def test_chat_with_all_opens_chat_after_the_save():
    result = run_directory("click:#chatWithAllBtn", STALE_SETTINGS)

    assert len(result["posts"]) == 1
    assert result["navigations"] == ["/chats?openSearch=1&scope=public"]


def test_first_toggle_with_nothing_saved_keeps_every_other_workspace_visible():
    result = run_directory(
        "click:#public-directory-table tbody .visibility-btn",
        {"darkModeEnabled": True},
        clicked="ws-b",
        clicked_visible=True,  # drawn visible, as chat uses every workspace
    )

    assert len(result["posts"]) == 1
    saved = result["posts"][0]["settings"]["publicDirectorySettings"]
    assert saved == {"ws-a": True, "ws-b": False, "ws-c": True}


def test_first_toggle_carries_over_the_older_saved_list():
    result = run_directory(
        "click:#public-directory-table tbody .visibility-btn",
        {"visiblePublicWorkspaceIds": ["ws-a"]},
        clicked="ws-b",
    )

    saved = result["posts"][0]["settings"]["publicDirectorySettings"]
    assert saved == {"ws-a": True, "ws-b": True, "ws-c": False}


def test_handoff_with_nothing_saved_writes_nothing():
    helper, persisted = load_handoff_helper(MEMBER_WORKSPACES, MEMBER_ROLES)
    user_settings = {"darkModeEnabled": True}

    assert helper("user-1", HANDOFF, user_settings) is False
    assert persisted == []
    assert "publicDirectorySettings" not in user_settings


def test_handoff_with_an_empty_map_writes_nothing():
    helper, persisted = load_handoff_helper(MEMBER_WORKSPACES, MEMBER_ROLES)

    assert helper("user-1", HANDOFF, {"publicDirectorySettings": {}}) is False
    assert persisted == []


def test_handoff_outside_the_older_saved_list_keeps_that_list():
    helper, persisted = load_handoff_helper(MEMBER_WORKSPACES, MEMBER_ROLES)
    user_settings = {"visiblePublicWorkspaceIds": ["ws-other"]}

    assert helper("user-1", HANDOFF, user_settings) is True
    assert persisted == [("user-1", "ws-member")]
    assert user_settings["publicDirectorySettings"] == {"ws-other": True, "ws-member": True}


def test_add_visible_with_nothing_saved_writes_nothing():
    assert load_add_visible({"darkModeEnabled": True})("ws-member") == []


def test_add_visible_carries_over_the_older_saved_list():
    writes = load_add_visible({"visiblePublicWorkspaceIds": ["ws-other"]})("ws-member")

    assert writes == [{"publicDirectorySettings": {"ws-other": True, "ws-member": True}}]


def test_add_visible_keeps_an_existing_map():
    writes = load_add_visible({"publicDirectorySettings": {"ws-a": False}})("ws-member")

    assert writes == [{"publicDirectorySettings": {"ws-a": False, "ws-member": True}}]


def run_all():
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_")]
    failures = 0
    for test in tests:
        try:
            test()
            print(f"PASS: {test.__name__}")
        except Exception as error:
            failures += 1
            print(f"FAIL: {test.__name__}: {error}")
    return failures == 0


if __name__ == "__main__":
    sys.exit(0 if run_all() else 1)
