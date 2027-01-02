#!/usr/bin/env python3
# test_conversation_access_routes.py
"""
Functional test for the routes that read a conversation through approved access.
Version: 1.0.504
Implemented in: 1.0.375

This test ensures that the routes only read, that each read is recorded before it is returned and
refused when it can't be, that Control Center shows the record, that a storage error is not shown,
that a reader has to have accepted the group's current agreement, and that nothing else in the
application uses a grant: the functions that let someone use a conversation must not learn about them.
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
        # Reads a legal workspace's own copy. It uses no grant and only builds the answer.
        "functions_case_reading.py",
        # Searches that copy. It asks the same questions about the person, for every search.
        "functions_case_conversation_search.py", "functions_case_search_index.py",
    },
    "functions_conversation_access_view": {
        "route_backend_conversation_access.py", "functions_case_reading.py",
        # Only the marker for masked text, and how messages are cleaned and split (see the test below).
        "functions_conversation_search_text.py", "functions_own_chat_index.py",
        "functions_own_chats.py",
    },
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
    assert (shown["label"], facts["Conversation ID"]) == ("Conversation read", "c1")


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


def refused_for_agreement(world, status=403, code="workspace_agreement_required"):
    response = world.client.get(READ)
    assert response.status_code == status and response.headers["Cache-Control"] == "no-store"
    body = response.get_json()
    assert set(body) == {"error", "error_code", "group_id"}
    assert (body["error_code"], body["group_id"]) == (code, "gx")
    assert "secret" not in repr(body) and "conversation_content_viewed" not in world.activities()


def test_a_read_waits_for_the_current_agreement(world):
    world.set_agreement()
    refused_for_agreement(world)
    # Knowing about the access, unlike reading, does not wait for it.
    assert world.client.get(f"{BASE}/grants").status_code == 200
    world.accept("olga")
    refused_for_agreement(world)
    world.accept("adam")
    assert world.client.get(READ).status_code == 200
    # The text changes while access is running: the next read is refused, and the grant still stands.
    world.activity.items.clear()
    world.set_agreement(version=2)
    refused_for_agreement(world)
    assert world.grants.items["g1"]["status"] == "active"
    world.accept("adam")
    assert world.client.get(READ).status_code == 200


def test_a_read_is_refused_when_the_agreement_cannot_be_checked(world):
    world.set_agreement()
    world.accept("adam")
    # As on a server that has not seen the acceptance yet.
    sys.modules["functions_workspace_agreement"]._accepted.clear()
    world.agreements.error = RuntimeError("AccountKey=secret")
    refused_for_agreement(world, 503, "workspace_agreement_unavailable")
    world.agreements.error = None
    assert world.client.get(READ).status_code == 200


def test_a_legal_workspace_asks_whatever_the_setting_says(world):
    world.groups["gx"].update(workspace_type="legal", lifecycle={"legal": {"since": "2026-09-01T00:00:00+00:00"}})
    refused_for_agreement(world)
    world.accept("adam")
    assert world.client.get(READ).status_code == 200


@pytest.mark.parametrize("agreement, setting", [({"enabled": False}, True), ({}, False), ({"ask_on": ["chat"]}, True)])
def test_a_group_that_does_not_ask_reads_nothing_more(world, agreement, setting):
    world.set_agreement(**agreement)
    world.settings["enable_group_workspace_agreements"] = setting
    world.agreements.error = RuntimeError("not read")
    assert world.client.get(READ).status_code == 200


def test_someone_who_may_not_read_is_not_told_about_the_agreement(world):
    world.set_agreement()
    world.user = "uma"
    assert set(world.client.get(READ).get_json()) == {"error", "code"}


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


def test_the_searches_take_only_how_text_is_shown(sources):
    """They search what a person can open themselves, so nothing that reads with a grant may reach them."""
    taken = {
        alias.name for file_name in (
            "functions_conversation_search_text.py", "functions_own_chat_index.py", "functions_own_chats.py",
        )
        for node in ast.walk(ast.parse(sources[file_name]))
        if isinstance(node, ast.ImportFrom) and node.module == "functions_conversation_access_view"
        for alias in node.names
    }
    assert taken == {"MASKED_MARKER", "checked_messages", "public_message", "split_into_turns"}


def test_only_the_check_reads_the_grants(sources):
    users = {file_name for file_name, source in sources.items() if GRANTS_CONTAINER in source}
    assert users == {"config.py", "functions_conversation_access.py", "functions_data_management.py"}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
