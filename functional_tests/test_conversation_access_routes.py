#!/usr/bin/env python3
# test_conversation_access_routes.py
"""
Functional test for the routes that read a conversation through approved access.
Version: 1.0.375
Implemented in: 1.0.375

This test ensures that the routes only read, that each read is recorded before it is returned and
refused when it can't be, that Control Center shows the record, that a storage error is not shown,
and that nothing else in the application uses a grant: the functions that let someone use a
conversation must not learn about them.
"""

import ast
import importlib
import sys
from pathlib import Path

import pytest
from flask import Flask

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP))
sys.path.insert(0, str(ROOT / "functional_tests"))

import functions_control_center_activity_display as display  # noqa: E402
from test_support.conversation_access_harness import World  # noqa: E402

BASE = "/api/workspaces/group/gx/conversation-access"
READ = f"{BASE}/conversations/c1"
GRANTS_CONTAINER = "cosmos_conversation_access_grants_container"
ALLOWED_IMPORTERS = {
    "functions_conversation_access": {
        "functions_conversation_access_view.py", "route_backend_conversation_access.py",
        "functions_conversation_access_requests.py", "route_backend_conversation_access_requests.py",
    },
    "functions_conversation_access_view": {"route_backend_conversation_access.py"},
}


def passthrough(function):
    return function


@pytest.fixture
def world(monkeypatch):
    state = World(monkeypatch)
    state.user = "adam"
    state.module(
        "functions_authentication", login_required=passthrough, user_required=passthrough,
        get_current_user_id=lambda: state.user,
    )
    state.module("swagger_wrapper", get_auth_security=lambda: None, swagger_route=lambda **_kwargs: passthrough)
    routes = importlib.import_module("route_backend_conversation_access")
    app = Flask(__name__)
    app.secret_key = "test"
    routes.register_route_backend_conversation_access(app)
    state.app, state.client = app, app.test_client()
    state.add_usage()
    state.add_grant()
    state.add_conversation("c1", {"role": "user", "content": "Who paid?"}, {"role": "assistant", "content": "Acme."})
    yield state
    state.close()


def test_a_read_is_recorded_and_not_cached(world):
    response = world.client.get(READ)
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    assert [entry["content"] for entry in response.get_json()["messages"]] == ["Who paid?", "Acme."]
    record = next(iter(world.activity.items.values()))
    assert (record["activity_type"], record["user_id"], record["workspace_context"]["group_id"]) == (
        "conversation_content_viewed", "adam", "gx",
    )
    details = record["conversation_access"]
    assert (details["conversation_id"], details["conversation_owner_id"], details["grant_id"], details["message_count"]) == (
        "c1", "sam", "g1", 2,
    )
    assert "Acme" not in repr(record)
    shown = display.describe_activity(record)
    facts = {fact["label"]: fact["value"] for fact in shown["facts"]}
    assert (shown["label"], facts["Conversation ID"]) == ("Conversation read with approved access", "c1")


def test_a_read_that_cannot_be_recorded_is_refused(world):
    world.activity.error = RuntimeError("AccountKey=secret")
    response = world.client.get(READ)
    assert response.status_code == 503
    assert "Acme" not in response.get_data(as_text=True) and "secret" not in response.get_data(as_text=True)


@pytest.mark.parametrize("user, path, expected", [
    ("olga", READ, 403), ("uma", READ, 403), ("adam", READ.replace("group/gx", "public/gx"), 404),
    ("adam", READ.replace("c1", "c9"), 404), ("uma", f"{BASE}/grants", 403),
])
def test_a_refused_read_says_why_and_leaves_no_view_record(world, user, path, expected):
    world.user = user
    response = world.client.get(path)
    assert response.status_code == expected and set(response.get_json()) == {"error", "code"}
    assert "conversation_content_viewed" not in world.activities()


def test_a_storage_error_is_not_shown(world):
    world.messages.error = RuntimeError("AccountKey=secret")
    response = world.client.get(READ)
    assert response.status_code == 503 and "secret" not in response.get_data(as_text=True)


def test_a_reader_can_see_their_own_grants(world):
    grants = world.client.get(f"{BASE}/grants").get_json()["grants"]
    assert [grant["id"] for grant in grants] == ["g1"]


def test_there_is_no_way_to_change_anything(world):
    rules = [rule for rule in world.app.url_map.iter_rules() if "conversation-access" in rule.rule]
    assert len(rules) == 2 and all(rule.methods <= {"GET", "HEAD", "OPTIONS"} for rule in rules)


@pytest.fixture(scope="module")
def sources():
    """Every application module that mentions the grants, read once."""
    texts = ((path.name, path.read_text(encoding="utf-8-sig")) for path in APP.rglob("*.py"))
    return {name: text for name, text in texts if any(marker in text for marker in (*ALLOWED_IMPORTERS, GRANTS_CONTAINER))}


def test_nothing_else_uses_a_grant(sources):
    """A new importer has to be reviewed: it must not let a grant reach a write, export or join."""
    found = {name: set() for name in ALLOWED_IMPORTERS}
    for file_name, source in sources.items():
        for node in ast.walk(ast.parse(source)):
            names = [node.module] if isinstance(node, ast.ImportFrom) else (
                [alias.name for alias in node.names] if isinstance(node, ast.Import) else []
            )
            for name in names:
                if name in found:
                    found[name].add(file_name)
    assert found == ALLOWED_IMPORTERS


def test_only_the_check_reads_the_grants(sources):
    users = {file_name for file_name, source in sources.items() if GRANTS_CONTAINER in source}
    assert users == {"config.py", "functions_conversation_access.py", "functions_data_management.py"}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
