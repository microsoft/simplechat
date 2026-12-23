#!/usr/bin/env python3
# test_map_history_access.py
"""
Functional test for who can restore a shared map and undo a change to it.
Version: 1.0.434
Implemented in: 1.0.434

This test ensures that a group's Owner and Admins, and the owner of a personal map, can restore a version and undo a
change through the browser routes, that a Document Manager can change a group map but not roll it back, that members,
people a map is shared with and people outside get nothing more than they had, that the map server refuses the same
people when SimpleChat's own check is taken away, and that agents have no function for either. The real routes, map
modules and map server answer every call, in memory.
"""

import contextlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest
from flask import Blueprint, Flask

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "functional_tests"))

from test_support import map_server_harness as harness  # noqa: E402
from test_support.shared_map_harness import (  # noqa: E402
    APP_DIR, DOCUMENTS, GROUP_CONVERSATION, PERSONAL_CONVERSATION, STATE, _stub, connect, map_action, points, reset_state,
    shared_map_modules,
)

PEOPLE = {"owner-1": "Owner", "admin-1": "Admin", "user-1": "DocumentManager", "user-2": "User"}


def _undecorated(function):
    return function


@contextlib.contextmanager
def browser():
    """The shared map routes on a Flask app, as the person in STATE["signed_in"]."""
    reset_state()
    STATE["signed_in"] = "user-1"
    STATE["roles"] = {("team-1", user_id): role for user_id, role in PEOPLE.items()}
    STATE["conversations"][GROUP_CONVERSATION]["members"] = list(PEOPLE)
    with harness.make_client() as test_client, shared_map_modules() as modules:
        session = connect(modules, test_client)
        extra = {
            "functions_authentication": _stub(
                "functions_authentication", get_current_user_id=lambda: STATE["signed_in"],
                get_current_user_info=lambda: {"displayName": f"Name of {STATE['signed_in']}"},
                login_required=_undecorated, user_required=_undecorated,
            ),
            # The snapshot route gives layers their tile tokens. No test here draws a tile, so no action is read.
            "functions_global_actions": _stub("functions_global_actions", get_global_action=lambda *args, **kwargs: None),
            "functions_group_actions": _stub("functions_group_actions", get_group_action=lambda *args, **kwargs: None),
            "functions_personal_actions": _stub("functions_personal_actions", get_personal_action=lambda *args, **kwargs: None),
            "swagger_wrapper": _stub(
                "swagger_wrapper", get_auth_security=lambda: [], swagger_route=lambda **kwargs: _undecorated,
            ),
        }
        saved = {name: sys.modules.get(name) for name in extra}
        sys.modules.update(extra)
        try:
            spec = importlib.util.spec_from_file_location("route_under_test", APP_DIR / "route_backend_shared_maps.py")
            routes = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(routes)
        finally:
            for name, module in saved.items():
                if module is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = module
        # The client that answers from memory. The real one would sign in to Azure.
        routes.MapServerClient = modules.functions_map_artifacts.MapServerClient
        blueprint = Blueprint("maps", __name__)
        routes.register_route_backend_shared_maps(blueprint)
        app = Flask(__name__)
        app.register_blueprint(blueprint)
        yield modules, session, app.test_client()


def make_map(modules, session, conversation_id, user_id="user-1"):
    """A map at version 3: made, then given two places, then two more."""
    STATE["identity"] = (user_id, conversation_id)
    action = map_action(modules, session)
    map_id = action.open_map(title="Harbour")["shared_map"]["map_id"]
    for start in (0, 2):
        assert action.add_to_map(features_json=json.dumps(points(4)[start:start + 2]))["success"] is True
    return action, map_id


def as_person(user_id):
    STATE["signed_in"] = user_id


def snapshot(client, map_id, **query):
    response = client.get(f"/api/shared-maps/{map_id}/snapshot", query_string=query)
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def restore(client, map_id, version, seen, **query):
    return client.post(
        f"/api/shared-maps/{map_id}/restore", query_string=query, json={"to_version": version, "seen_version": seen},
    )


def undo(client, map_id, change_id, **query):
    return client.post(f"/api/shared-maps/{map_id}/changes/{change_id}/undo", query_string=query)


@pytest.mark.parametrize("user_id", list(PEOPLE))
def test_a_group_map_goes_back_only_for_the_owner_and_admins(user_id):
    allowed = PEOPLE[user_id] in ("Owner", "Admin")
    with browser() as (modules, session, client):
        _action, map_id = make_map(modules, session, GROUP_CONVERSATION)
        document_id = modules.functions_map_artifacts.map_document_id(map_id)
        as_person(user_id)
        for query in ({"conversation_id": GROUP_CONVERSATION}, {"document_id": document_id, "workspace": "group:team-1"}):
            shown = snapshot(client, map_id, **query)
            assert shown["access"]["can_restore"] is allowed
            assert shown["access"]["can_write"] is (PEOPLE[user_id] != "User")
            seen = shown["version"]
            changes = client.get(f"/api/shared-maps/{map_id}/changes", query_string=query)
            assert changes.status_code == 200, "everyone who can open the map sees its history"
            assert [item["undoable"] for item in changes.get_json()["items"]][:3] == [False, True, True]

            if not allowed:
                for response in (restore(client, map_id, 2, seen, **query), undo(client, map_id, "C-000003", **query)):
                    assert (response.status_code, response.get_json()["error_code"]) == (403, "restore_not_allowed")
                assert snapshot(client, map_id, **query)["version"] == seen
                continue
            assert restore(client, map_id, 2, seen, **query).status_code == 200
            after = snapshot(client, map_id, **query)
            assert (len(after["markers"]), after["version"]) == (2, seen + 1)
            assert undo(client, map_id, f"C-{seen + 1:06d}", **query).status_code == 200
            assert len(snapshot(client, map_id, **query)["markers"]) == 4
        if allowed:
            entry = client.get(f"/api/shared-maps/{map_id}/changes", query_string={**query, "since_version": 3}).get_json()["items"][0]
            assert (entry["action"], entry["actor"]["display_name"]) == ("restore", f"Name of {user_id}")
            assert "agent" not in entry["actor"]


def test_a_personal_map_goes_back_only_for_its_owner():
    with browser() as (modules, session, client):
        _action, map_id = make_map(modules, session, PERSONAL_CONVERSATION)
        document_id = modules.functions_map_artifacts.map_document_id(map_id)
        DOCUMENTS["user"].records[document_id]["shared_user_ids"] = ["user-2,approved"]
        document = {"document_id": document_id, "workspace": "personal"}

        as_person("user-2")
        assert snapshot(client, map_id, **document)["access"]["can_restore"] is False
        assert restore(client, map_id, 2, 3, **document).status_code == 403
        assert undo(client, map_id, "C-000003", **document).status_code == 403
        as_person("owner-1")
        assert restore(client, map_id, 2, 3, **document).status_code == 404
        assert restore(client, map_id, 2, 3, conversation_id=PERSONAL_CONVERSATION).status_code == 404

        as_person("user-1")
        assert snapshot(client, map_id, **document)["access"]["can_restore"] is True
        restored = restore(client, map_id, 2, 3, conversation_id=PERSONAL_CONVERSATION)
        assert restored.status_code == 200 and restored.get_json()["status"] == "complete"
        assert len(snapshot(client, map_id, **document)["markers"]) == 2
        undone = undo(client, map_id, "C-000004", **document)
        assert undone.status_code == 200 and len(snapshot(client, map_id, **document)["markers"]) == 4
        # Its entry in Documents follows, so the search summary is made again.
        assert DOCUMENTS["user"].records[document_id]["artifact_version"] == 5


def test_a_map_that_moved_on_is_not_restored_unseen():
    with browser() as (modules, session, client):
        action, map_id = make_map(modules, session, PERSONAL_CONVERSATION)
        assert action.add_to_map(features_json=json.dumps(points(5)[4:]))["success"] is True
        query = {"conversation_id": PERSONAL_CONVERSATION}
        stale = restore(client, map_id, 2, 3, **query)
        assert (stale.status_code, stale.get_json()["error_code"]) == (409, "map_changed")
        assert snapshot(client, map_id, **query)["version"] == 4
        for body in (None, {}, {"to_version": 2}, {"to_version": "2", "seen_version": 4}, {"to_version": True, "seen_version": 4}):
            response = client.post(f"/api/shared-maps/{map_id}/restore", query_string=query, json=body)
            assert response.status_code == 400, body
        assert undo(client, map_id, "F-0001", **query).status_code == 400


def test_the_switch_and_an_older_map_server_turn_it_off():
    with browser() as (modules, session, client):
        _action, map_id = make_map(modules, session, PERSONAL_CONVERSATION)
        query = {"conversation_id": PERSONAL_CONVERSATION}
        STATE["settings"]["enable_map_restore"] = False
        assert snapshot(client, map_id, **query)["access"]["can_restore"] is False
        assert restore(client, map_id, 2, 3, **query).status_code == 404
        assert undo(client, map_id, "C-000003", **query).status_code == 404
        STATE["settings"]["enable_map_restore"] = True

        modules.functions_shared_maps._SERVER_VERSIONS.put(STATE["settings"]["shared_map_server_url"], (0, 5, 0))
        assert snapshot(client, map_id, **query)["access"]["can_restore"] is False
        outdated = restore(client, map_id, 2, 3, **query)
        assert (outdated.status_code, outdated.get_json()["error_code"]) == (503, "map_server_outdated")


def test_the_map_server_checks_the_person_again():
    with browser() as (modules, session, _client):
        action, map_id = make_map(modules, session, GROUP_CONVERSATION)
        client, manager = action._shared_map_client(), action._shared_map_actor()
        assert (manager.can_write, manager.can_restore) == (True, False)
        for call in (lambda: client.restore_map(manager, map_id, 2), lambda: client.undo_change(manager, map_id, "C-000003")):
            with pytest.raises(modules.functions_shared_maps.SharedMapError) as refused:
                call()
            assert (refused.value.status, refused.value.code) == (403, "restore_not_allowed")
        # The permission travels with these two calls only, so an older map server never sees it.
        assert "can_restore" not in manager.header_payload(write=True)


def test_agents_have_no_way_to_go_back():
    with browser() as (modules, _session, _client):
        names = modules.functions_shared_map_action.SHARED_MAP_FUNCTION_NAMES
        assert not [name for name in names if "restore" in name or "undo" in name]
    source = (APP_DIR / "functions_shared_map_action.py").read_text(encoding="utf-8")
    assert "restore_map" not in source and "undo_change" not in source


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
